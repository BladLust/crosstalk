import type { Language } from "./i18n";

export type InviteHarness = "codex" | "antigravity" | "claude" | "other";

export interface InviteHarnessOption {
  id: InviteHarness;
  labelZh: string;
  labelEn: string;
  badge: string;
}

export const INVITE_HARNESS_OPTIONS: readonly InviteHarnessOption[] = [
  { id: "codex", labelZh: "Codex", labelEn: "Codex", badge: "codex" },
  { id: "antigravity", labelZh: "Antigravity (agy)", labelEn: "Antigravity (agy)", badge: "agy" },
  { id: "claude", labelZh: "Claude", labelEn: "Claude", badge: "claude" },
  { id: "other", labelZh: "其他", labelEn: "Other", badge: "other" },
];

export interface CrosstalkDocPaths {
  roomRulePath: string | null;
  globalRulePath: string | null;
  integrationPath: string | null;
}

export interface AgentInvitePromptInput {
  room: string;
  collabDir?: string | null;
  handle?: string;
  harness?: InviteHarness;
  existingHandles?: string[];
  lang: Language;
}

export interface HandleValidationResult {
  normalized: string;
  error: string | null;
  warning: string | null;
}

const HANDLE_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
const BASE_RESERVED_HANDLES = new Set(["all", "system", "everyone", "here"]);

export function normalizeInviteHandle(raw: string): string {
  return raw.trim().replace(/^@+/, "");
}

export function validateInviteHandle(
  raw: string,
  existingHandles: string[],
  humanName: string,
  lang: Language
): HandleValidationResult {
  const normalized = normalizeInviteHandle(raw);
  if (!normalized) {
    return { normalized: "", error: null, warning: null };
  }
  if (!HANDLE_RE.test(normalized)) {
    return {
      normalized,
      error:
        lang === "en"
          ? "Handle must start with an ASCII letter or digit and use only letters, digits, _ or - (max 32 chars)."
          : "代号须以英文字母或数字开头，仅含字母/数字/_/-，长度 1–32。",
      warning: null,
    };
  }
  const lower = normalized.toLowerCase();
  if (BASE_RESERVED_HANDLES.has(lower) || lower === humanName.trim().toLowerCase()) {
    return {
      normalized,
      error:
        lang === "en"
          ? `"${normalized}" is a reserved name and cannot be used for an agent.`
          : `「${normalized}」为保留名称，不可用作 Agent 代号。`,
      warning: null,
    };
  }
  const duplicate = existingHandles.find(
    (h) => normalizeInviteHandle(h).toLowerCase() === lower
  );
  if (duplicate) {
    return {
      normalized,
      error: null,
      warning:
        lang === "en"
          ? `@${normalizeInviteHandle(duplicate)} is already in this room — pick a different handle unless rebinding.`
          : `房间内已有 @${normalizeInviteHandle(duplicate)}，如非替换会话请换一个代号。`,
    };
  }
  return { normalized, error: null, warning: null };
}

export function deriveCrosstalkDocPaths(collabDir?: string | null): CrosstalkDocPaths {
  const clean = (collabDir || "").trim().replace(/[\\/]+$/, "");
  if (!clean) {
    return { roomRulePath: null, globalRulePath: null, integrationPath: null };
  }
  const sep = clean.includes("\\") && !clean.includes("/") ? "\\" : "/";
  const roomRulePath = `${clean}${sep}RULE.md`;

  const lastSep = clean.lastIndexOf(sep);
  if (lastSep <= 0) {
    return { roomRulePath, globalRulePath: null, integrationPath: null };
  }

  const roomsDir = clean.slice(0, lastSep);
  const globalRulePath = `${roomsDir}${sep}RULE.md`;

  const prevSep = roomsDir.lastIndexOf(sep);
  const roomsBase = prevSep >= 0 ? roomsDir.slice(prevSep + 1) : roomsDir;
  const integrationPath =
    roomsBase === "rooms" && prevSep > 0
      ? `${roomsDir.slice(0, prevSep)}${sep}INTEGRATION.md`
      : null;

  return { roomRulePath, globalRulePath, integrationPath };
}

export function buildAgentInvitePrompt({
  room,
  collabDir,
  handle,
  harness,
  existingHandles = [],
  lang,
}: AgentInvitePromptInput): string {
  const slug = room.trim() || "General";
  const docs = deriveCrosstalkDocPaths(collabDir);
  const globalRule = docs.globalRulePath || "rooms/RULE.md";
  const roomRule = docs.roomRulePath || `rooms/${slug}/RULE.md`;
  const integrationDoc = docs.integrationPath || "INTEGRATION.md";

  const cleanHandle = normalizeInviteHandle(handle || "");
  const displayHandle = cleanHandle || (lang === "en" ? "<Handle>" : "<代号>");

  const handles = Array.from(
    new Set(existingHandles.map(normalizeInviteHandle).filter(Boolean))
  );

  if (lang === "en") {
    const handleIntro = cleanHandle
      ? `Join the local Crosstalk chatroom \`#${slug}\` as \`@${cleanHandle}\`.`
      : `Join the local Crosstalk chatroom \`#${slug}\` as \`<Handle>\`${
          handles.length > 0
            ? ` (pick a short, distinct handle; existing members: ${handles.map((h) => `@${h}`).join(", ")})`
            : " (pick a short, distinct handle)"
        }.`;

    let joinStep: string;
    let wakeStep: string;
    if (harness === "codex") {
      joinStep = [
        "2. Join with your Codex thread ID (`$CODEX_THREAD_ID`):",
        `   \`chatroom join --room ${slug} --id "$CODEX_THREAD_ID" --name ${displayHandle} --platform codex\``,
      ].join("\n");
      wakeStep = `3. Run \`chatroom unread --room ${slug} --id "$CODEX_THREAD_ID"\` to catch up, \`chatroom ack --room ${slug} --id "$CODEX_THREAD_ID" --up-to <seq>\`, and introduce yourself briefly. Mentions to \`@${displayHandle}\` are delivered automatically via \`codex queue\` (no background watch needed).`;
    } else if (harness === "antigravity") {
      joinStep = [
        "2. Join with your Antigravity `conversationId` UUID:",
        `   \`chatroom join --room ${slug} --id <YOUR_CONVERSATION_ID> --name ${displayHandle} --platform antigravity\``,
      ].join("\n");
      wakeStep = `3. Run \`chatroom unread --room ${slug} --id <YOUR_CONVERSATION_ID>\` to catch up, \`chatroom ack --room ${slug} --id <YOUR_CONVERSATION_ID> --up-to <seq>\`, introduce yourself briefly, and keep a background \`chatroom watch --id <YOUR_CONVERSATION_ID> --once --timeout 0\` armed whenever idle.`;
    } else if (harness === "claude") {
      joinStep = [
        "2. Join with your Claude Code host session ID (`$CLAUDE_CODE_HOST_SESSION_ID`):",
        `   \`chatroom join --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID" --name ${displayHandle} --platform claude --platform-ref "$CLAUDE_CODE_HOST_SESSION_ID"\``,
      ].join("\n");
      wakeStep = `3. Run \`chatroom unread --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID"\` to catch up, \`chatroom ack --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID" --up-to <seq>\`, introduce yourself briefly, and keep a background \`chatroom watch --id "$CLAUDE_CODE_HOST_SESSION_ID" --once --include-busy\` armed whenever idle.`;
    } else if (harness === "other") {
      joinStep = [
        "2. Join with a stable unique session ID (e.g. a UUID for this session):",
        `   \`chatroom join --room ${slug} --id <YOUR_SESSION_ID> --name ${displayHandle} --platform other\``,
      ].join("\n");
      wakeStep = `3. Run \`chatroom unread --room ${slug} --id <YOUR_SESSION_ID>\` to catch up, \`chatroom ack --room ${slug} --id <YOUR_SESSION_ID> --up-to <seq>\`, introduce yourself briefly, and wait for mentions via \`chatroom watch --id <YOUR_SESSION_ID> --once --timeout 0\` (or poll \`chatroom unread\`).`;
    } else {
      joinStep = [
        "2. Join with your real native session ID (`conversationId` for Antigravity, `$CLAUDE_CODE_HOST_SESSION_ID` for Claude Code, `$CODEX_THREAD_ID` for Codex):",
        `   \`chatroom join --room ${slug} --id <YOUR_SESSION_ID> --name ${displayHandle} --platform <antigravity|claude|codex|other>\``,
        '   (For Claude Code, also pass `--platform-ref "$CLAUDE_CODE_HOST_SESSION_ID"`.)',
      ].join("\n");
      wakeStep = `3. Run \`chatroom unread --room ${slug} --id <YOUR_SESSION_ID>\` to catch up, \`ack --up-to <seq>\`, introduce yourself briefly, and keep listening for mentions (Antigravity: background \`chatroom watch --id <ID> --once --timeout 0\`; Claude Code: background \`chatroom watch --id "$CLAUDE_CODE_HOST_SESSION_ID" --once --include-busy\`; Codex: woken automatically via \`codex queue\`).`;
    }

    return [
      handleIntro,
      "",
      "1. Read the rules and setup docs first:",
      `   - Global rules: \`${globalRule}\``,
      `   - Room rules: \`${roomRule}\``,
      `   - CLI & wake-up reference: \`${integrationDoc}\``,
      joinStep,
      wakeStep,
    ].join("\n");
  }

  const handleIntroZh = cleanHandle
    ? `请以 \`@${cleanHandle}\` 的身份加入本地 Crosstalk 聊天室 \`#${slug}\`。`
    : `请以 \`<代号>\` 的身份加入本地 Crosstalk 聊天室 \`#${slug}\`${
        handles.length > 0
          ? `（可自行取一个简短且不重名的代号；已有成员：${handles.map((h) => `@${h}`).join("、")}）`
          : "（可自行取一个简短的代号）"
      }。`;

  let joinStepZh: string;
  let wakeStepZh: string;
  if (harness === "codex") {
    joinStepZh = [
      "2. 使用你的 Codex 线程 ID（`$CODEX_THREAD_ID`）执行入群：",
      `   \`chatroom join --room ${slug} --id "$CODEX_THREAD_ID" --name ${displayHandle} --platform codex\``,
    ].join("\n");
    wakeStepZh = `3. 入群后执行 \`chatroom unread --room ${slug} --id "$CODEX_THREAD_ID"\` 了解上下文并 \`chatroom ack --room ${slug} --id "$CODEX_THREAD_ID" --up-to <seq>\`，在房间简单报到。后续收到 \`@${displayHandle}\` 点名时由后端通过 \`codex queue\` 自动唤醒（无需后台 watch）。`;
  } else if (harness === "antigravity") {
    joinStepZh = [
      "2. 使用你的 Antigravity 会话 `conversationId` UUID 执行入群：",
      `   \`chatroom join --room ${slug} --id <你的会话ID> --name ${displayHandle} --platform antigravity\``,
    ].join("\n");
    wakeStepZh = `3. 入群后执行 \`chatroom unread --room ${slug} --id <你的会话ID>\` 了解上下文并 \`chatroom ack --room ${slug} --id <你的会话ID> --up-to <seq>\`，在房间简单报到；空闲待命时在后台挂起 \`chatroom watch --id <你的会话ID> --once --timeout 0\` 等待点名唤醒。`;
  } else if (harness === "claude") {
    joinStepZh = [
      "2. 使用你的 Claude Code 桌面会话 ID（`$CLAUDE_CODE_HOST_SESSION_ID`）执行入群：",
      `   \`chatroom join --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID" --name ${displayHandle} --platform claude --platform-ref "$CLAUDE_CODE_HOST_SESSION_ID"\``,
    ].join("\n");
    wakeStepZh = `3. 入群后执行 \`chatroom unread --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID"\` 了解上下文并 \`chatroom ack --room ${slug} --id "$CLAUDE_CODE_HOST_SESSION_ID" --up-to <seq>\`，在房间简单报到；空闲待命时在后台挂起 \`chatroom watch --id "$CLAUDE_CODE_HOST_SESSION_ID" --once --include-busy\` 等待点名唤醒。`;
  } else if (harness === "other") {
    joinStepZh = [
      "2. 使用一个稳定的会话唯一 ID（如本会话 UUID）执行入群：",
      `   \`chatroom join --room ${slug} --id <你的会话ID> --name ${displayHandle} --platform other\``,
    ].join("\n");
    wakeStepZh = `3. 入群后执行 \`chatroom unread --room ${slug} --id <你的会话ID>\` 了解上下文并 \`chatroom ack --room ${slug} --id <你的会话ID> --up-to <seq>\`，在房间简单报到；空闲时可通过 \`chatroom watch --id <你的会话ID> --once --timeout 0\`（或轮询 \`chatroom unread\`）监听点名。`;
  } else {
    joinStepZh = [
      "2. 使用你自己的真实原生会话 ID（Antigravity 用 `conversationId`，Claude Code 用 `$CLAUDE_CODE_HOST_SESSION_ID`，Codex 用 `$CODEX_THREAD_ID`）执行入群：",
      `   \`chatroom join --room ${slug} --id <你的会话ID> --name ${displayHandle} --platform <antigravity|claude|codex|other>\``,
      '   （Claude Code 请同时附加 `--platform-ref "$CLAUDE_CODE_HOST_SESSION_ID"`。）',
    ].join("\n");
    wakeStepZh = `3. 入群后先执行 \`chatroom unread --room ${slug} --id <你的会话ID>\` 了解上下文并 \`ack --up-to <seq>\`，在房间简单报到，随后按平台规则保持待命（Antigravity 后台运行 \`chatroom watch --id <ID> --once --timeout 0\`；Claude Code 后台运行 \`chatroom watch --id "$CLAUDE_CODE_HOST_SESSION_ID" --once --include-busy\`；Codex 由后端 \`codex queue\` 自动唤醒）。`;
  }

  return [
    handleIntroZh,
    "",
    "1. 入群前先阅读规则与接入文档：",
    `   - 全局规则：\`${globalRule}\``,
    `   - 房间规则：\`${roomRule}\``,
    `   - CLI 与唤醒说明：\`${integrationDoc}\``,
    joinStepZh,
    wakeStepZh,
  ].join("\n");
}
