/**
 * 复制文本到剪贴板；返回是否成功（调用方据此给用户反馈，别静默吞掉）。
 *
 * 为什么要降级：`navigator.clipboard` **只在安全上下文（HTTPS / localhost）存在**。本平台是
 * 「内网 HTTP + 域名 HTTPS」双入口，HTTP 入口下它是 `undefined`——直接调会抛错。聊天页「回答
 * 下方的复制按钮」当年就因为这个静默失效（错误还被空 catch 吞了，用户只看到"点了没用"）。
 * AuthCenterPage 早先单独写过一次降级，这里收敛成共用实现。
 */
export async function copyText(text: string): Promise<boolean> {
  // 可选链：API 不存在时直接走降级，而不是抛错
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // 用户拒绝授权 / 文档失焦等 → 再用老 API 试一次
    }
  }
  return legacyCopy(text);
}

/** 老 API 降级：临时 textarea + document.execCommand('copy')（HTTP 下仍可用）。 */
function legacyCopy(text: string): boolean {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', ''); // 防移动端弹键盘
  // 固定在视口内但不可见：position:fixed 避免页面滚动跳动
  ta.style.position = 'fixed';
  ta.style.top = '0';
  ta.style.left = '0';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  try {
    ta.select();
    ta.setSelectionRange(0, ta.value.length); // iOS Safari 需要显式范围
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    document.body.removeChild(ta);
  }
}
