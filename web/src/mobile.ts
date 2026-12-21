import type { Language } from "./i18n";

export const MOBILE_BREAKPOINT_PX = 768;
export const SHORT_VIEWPORT_HEIGHT_PX = 500;

export interface EnterKeyContext {
  key: string;
  shiftKey: boolean;
  altKey: boolean;
  isComposing: boolean;
  isTouchLike: boolean;
}

/**
 * Desktop keyboards send on Enter and insert a newline on Shift+Enter.
 * On coarse-pointer touch screens (phones/tablets without a hardware Shift key),
 * Enter inserts a newline so users never trigger send/auth modals accidentally.
 */
export function shouldSendOnEnter(ctx: EnterKeyContext): boolean {
  if (ctx.key !== "Enter" || ctx.isComposing || ctx.isTouchLike) {
    return false;
  }
  return !ctx.shiftKey && !ctx.altKey;
}

export function composerPlaceholderForViewport(
  activeSlug: string,
  noRoomPlaceholder: string,
  opts: { isMobile: boolean; isTouchLike: boolean; lang?: Language }
): string {
  if (!activeSlug) return noRoomPlaceholder;
  const isEn = opts.lang === "en";
  if (opts.isMobile || opts.isTouchLike) {
    return isEn
      ? `Message #${activeSlug}… (@mention to wake)`
      : `在 #${activeSlug} 发言…（@点名触发唤醒）`;
  }
  return isEn
    ? `Message #${activeSlug}… (Enter to send · Shift+Enter newline · Tab/Shift+Tab outline · drop or paste files)`
    : `在 #${activeSlug} 发言…（Enter 发送 · Shift+Enter 换行续写列表 · Tab/Shift+Tab 子标题 · 拖拽或粘贴文件）`;
}
