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
  opts: { isMobile: boolean; isTouchLike: boolean }
): string {
  if (!activeSlug) return noRoomPlaceholder;
  if (opts.isMobile || opts.isTouchLike) {
    return `在 #${activeSlug} 发言…（@点名触发唤醒）`;
  }
  return `在 #${activeSlug} 发言…（Enter 发送 · Shift+Enter 换行并自动续写 1. / - 列表 · 拖拽或粘贴文件）`;
}
