import type { ReactNode } from 'react';
import { ArrowUpRight, type LucideIcon } from 'lucide-react';
import { cn } from '@/lib/utils';

/**
 * 合规检查页三张辅助能力卡共用的「单行横向条」。
 *
 * 为什么统一成一条：三张卡此前各写一套圆角/内边距/字号，还在卡内塞表格与说明，
 * 页面显得零碎。现在外观只在这里定义，明细一律进全屏看板。
 */
export function CapStrip({ children }: { children: ReactNode }) {
  return (
    <div className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-card shadow-sm">
      {children}
    </div>
  );
}

export function CapRow({
  Icon, iconClass, title, badge, actions, onClick, disabled, children,
}: {
  Icon: LucideIcon;
  /** 图标底色，沿用各能力已有的语义色 */
  iconClass: string;
  title: string;
  /** 口径徽标（月度 · 25 项 / 按任务检测） */
  badge?: ReactNode;
  /** 右侧操作；容器已 stopPropagation，点按钮不会触发整行跳转 */
  actions?: ReactNode;
  onClick?: () => void;
  /** 无产出：整行不可点、不显示箭头 */
  disabled?: boolean;
  /** 状态 chip 与简短 meta */
  children?: ReactNode;
}) {
  const clickable = Boolean(onClick) && !disabled;
  return (
    <div
      role={clickable ? 'button' : undefined}
      tabIndex={clickable ? 0 : undefined}
      onClick={clickable ? onClick : undefined}
      onKeyDown={clickable ? (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onClick?.();
        }
      } : undefined}
      className={cn(
        'flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-3 transition-colors',
        clickable && 'group cursor-pointer hover:bg-muted/30',
      )}
    >
      <span className={cn('flex size-8 shrink-0 items-center justify-center rounded-lg', iconClass)}>
        <Icon className="size-4" />
      </span>
      <span className="shrink-0 text-sm font-semibold">{title}</span>
      {badge}
      <span className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted-foreground">
        {children}
      </span>
      <span className="ml-auto flex shrink-0 items-center gap-1" onClick={(e) => e.stopPropagation()}>
        {actions}
        {clickable && (
          <ArrowUpRight className="size-4 text-muted-foreground/60 group-hover:text-foreground" />
        )}
      </span>
    </div>
  );
}
