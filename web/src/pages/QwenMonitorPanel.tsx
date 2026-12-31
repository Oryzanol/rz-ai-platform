import { useMemo, useState } from 'react';
import { CheckCircle2 } from 'lucide-react';
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import type {
  MonitorCard, MonitorChart, MonitorListItem, MonitorMetrics, MonitorStatus,
} from '@/api/monitor';

const CARD_TONE: Record<MonitorStatus, string> = {
  ok: 'text-success',
  watch: 'text-amber-600',
  warn: 'text-destructive',
  error: 'text-destructive',
  unknown: 'text-muted-foreground',
};

type LeftPane = 'logs' | 'charts';
type Channel = 'platform' | 'gateway';

export function QwenMonitorPanel({
  metrics, loading,
}: {
  metrics: MonitorMetrics | null;
  loading: boolean;
}) {
  const [pane, setPane] = useState<LeftPane>('logs');
  const [channel, setChannel] = useState<Channel>('platform');
  const stream = useMemo(() => {
    const key = channel === 'platform' ? 'stream_platform' : 'stream_gateway';
    return metrics?.lists.find((item) => item.key === key)?.items || [];
  }, [metrics, channel]);

  return (
    <div className="space-y-4 xl:col-span-3">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {(metrics?.cards || []).map((card) => (
          <KpiCard key={card.key} card={card} loading={loading && !metrics} />
        ))}
        {!metrics?.cards.length && (
          <Card className="sm:col-span-2 xl:col-span-3">
            <CardContent className="py-8 text-center text-sm text-muted-foreground">
              {loading ? '正在读取 Qwen 指标…' : '还没有可用的 Qwen 快照'}
            </CardContent>
          </Card>
        )}
      </div>

      <Card className="overflow-hidden">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center gap-4">
            <PaneTab active={pane === 'logs'} onClick={() => setPane('logs')}>流水日志</PaneTab>
            <PaneTab active={pane === 'charts'} onClick={() => setPane('charts')}>指标趋势</PaneTab>
          </div>
          <p className="text-xs text-muted-foreground">
            {pane === 'logs' ? '近 24 小时成功与失败调用，失败标红' : '近 3 天指标走势，每张图独立纵轴'}
          </p>
        </CardHeader>
        <CardContent className="px-4 pb-4">
          {pane === 'logs' ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-4">
                <PaneTab active={channel === 'platform'} onClick={() => setChannel('platform')}>平台调用</PaneTab>
                <PaneTab active={channel === 'gateway'} onClick={() => setChannel('gateway')}>网关调用</PaneTab>
              </div>
              <StreamList items={stream} loading={loading && !metrics} />
            </div>
          ) : (
            <ChartGrid charts={metrics?.charts || []} loading={loading && !metrics} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function KpiCard({ card, loading }: { card: MonitorCard; loading: boolean }) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="text-sm font-medium text-muted-foreground">{card.label}</CardTitle>
      </CardHeader>
      <CardContent>
        <p className={cn('text-2xl font-semibold tabular-nums', CARD_TONE[card.status] || '')}>
          {loading ? '—' : `${card.value ?? '—'}${card.unit || ''}`}
        </p>
        <p className="mt-1 text-xs text-muted-foreground">{card.hint}</p>
      </CardContent>
    </Card>
  );
}

function PaneTab({
  active, onClick, children,
}: {
  active: boolean;
  onClick: () => void;
  children: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        'relative pb-1 text-sm transition-colors',
        active ? 'font-semibold text-foreground' : 'font-normal text-muted-foreground hover:text-foreground',
      )}
    >
      {children}
      {active && <span className="absolute inset-x-0 -bottom-px h-0.5 rounded-full bg-primary" />}
    </button>
  );
}

function StreamList({ items, loading }: { items: MonitorListItem[]; loading: boolean }) {
  if (loading) return <p className="py-8 text-center text-sm text-muted-foreground">正在读取调用流水…</p>;
  if (!items.length) {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-success">
        <CheckCircle2 className="size-4" />
        近 24 小时没有这类调用记录
      </div>
    );
  }
  return (
    <ul className="max-h-[520px] overflow-auto">
      {items.map((item, idx) => {
        const failed = item.outcome === 'fail';
        return (
          <li key={`${item.time}-${item.thread}-${idx}`} className="py-1">
            <p className={cn('text-[11px] leading-4', failed ? 'text-destructive' : 'text-muted-foreground')}>
              {item.time} {item.thread} {item.type ? `· ${item.type}` : ''}
            </p>
            <p className={cn('text-xs leading-5', failed ? 'text-destructive' : 'text-foreground')}>
              {item.text}
            </p>
          </li>
        );
      })}
    </ul>
  );
}

function ChartGrid({ charts, loading }: { charts: MonitorChart[]; loading: boolean }) {
  if (loading) return <p className="py-8 text-center text-sm text-muted-foreground">正在读取 3 天趋势…</p>;
  if (!charts.length) {
    return <p className="py-8 text-center text-sm text-muted-foreground">还没有可用的趋势数据</p>;
  }
  return (
    <div className="grid gap-4 md:grid-cols-2">
      {charts.map((chart) => (
        <div key={chart.key} className="min-w-0">
          <p className="mb-1 text-xs font-medium" style={{ color: chart.color }}>
            {chart.label}{chart.unit ? `（${chart.unit}）` : ''}
          </p>
          <div className="h-[140px]">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chart.points} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" className="stroke-border" />
                <XAxis dataKey="t" tick={{ fontSize: 10 }} minTickGap={24} />
                <YAxis tick={{ fontSize: 10 }} width={36} domain={['auto', 'auto']} />
                <Tooltip
                  formatter={(value) => [`${value ?? '—'}${chart.unit || ''}`, chart.label]}
                  labelFormatter={(_, payload) => payload?.[0]?.payload?.ts || ''}
                />
                <Line
                  type="monotone"
                  dataKey="v"
                  stroke={chart.color}
                  strokeWidth={2}
                  dot={false}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      ))}
    </div>
  );
}
