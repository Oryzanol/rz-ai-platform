import { useMemo } from 'react';
import { CheckCircle2 } from 'lucide-react';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import type {
  MonitorCard, MonitorListItem, MonitorMetrics, MonitorStatus,
} from '@/api/monitor';

const CARD_TONE: Record<MonitorStatus, string> = {
  ok: 'text-success',
  watch: 'text-amber-600',
  warn: 'text-destructive',
  error: 'text-destructive',
  unknown: 'text-muted-foreground',
};

export type RagChannel = 'embedding' | 'reranker' | 'mineru';

const RAG_CHANNEL_TABS: { id: RagChannel; name: string }[] = [
  { id: 'embedding', name: 'Embedding' },
  { id: 'reranker', name: 'Reranker' },
  { id: 'mineru', name: 'MinerU' },
];

const STREAM_KEY: Record<RagChannel, string> = {
  embedding: 'stream_embedding',
  reranker: 'stream_reranker',
  mineru: 'stream_mineru',
};

const STREAM_HINT: Record<RagChannel, string> = {
  embedding: '近 24 小时成功与失败调用，失败标红',
  reranker: '精排成功默认不写 INFO 日志，这里只显示失败和降级',
  mineru: '近 24 小时解析开始、完成、失败与降级，失败标红',
};

export function RagDepsMonitorPanel({
  metrics, loading, channel, onChannelChange,
}: {
  metrics: MonitorMetrics | null;
  loading: boolean;
  channel: RagChannel;
  onChannelChange: (channel: RagChannel) => void;
}) {
  const cards = useMemo(() => {
    const prefix = `${channel}_`;
    return (metrics?.cards || []).filter((card) => card.key.startsWith(prefix));
  }, [metrics, channel]);
  const stream = useMemo(() => {
    return metrics?.lists.find((item) => item.key === STREAM_KEY[channel])?.items || [];
  }, [metrics, channel]);

  return (
    <div className="space-y-4 xl:col-span-3">
      <div className="flex flex-wrap items-center gap-4">
        {RAG_CHANNEL_TABS.map((tab) => (
          <PaneTab
            key={tab.id}
            active={channel === tab.id}
            onClick={() => onChannelChange(tab.id)}
          >
            {tab.name}
          </PaneTab>
        ))}
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        {cards.map((card) => (
          <KpiCard key={card.key} card={card} loading={loading && !metrics} />
        ))}
        {!cards.length && (
          <Card className="sm:col-span-2">
            <CardContent className="py-8 text-center text-sm text-muted-foreground">
              {loading ? '正在读取检索与解析指标…' : '还没有可用的检索与解析快照'}
            </CardContent>
          </Card>
        )}
      </div>

      <Card className="overflow-hidden">
        <CardHeader className="pb-3">
          <CardTitle>流水日志</CardTitle>
          <p className="text-xs text-muted-foreground">{STREAM_HINT[channel]}</p>
        </CardHeader>
        <CardContent className="px-4 pb-4">
          <StreamList items={stream} loading={loading && !metrics} empty={emptyText(channel)} />
        </CardContent>
      </Card>
    </div>
  );
}

function emptyText(channel: RagChannel): string {
  if (channel === 'reranker') return '近 24 小时没有精排失败或降级记录';
  if (channel === 'mineru') return '近 24 小时没有解析记录';
  return '近 24 小时没有 Embedding 调用记录';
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

function StreamList({
  items, loading, empty,
}: {
  items: MonitorListItem[];
  loading: boolean;
  empty: string;
}) {
  if (loading) return <p className="py-8 text-center text-sm text-muted-foreground">正在读取调用流水…</p>;
  if (!items.length) {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-success">
        <CheckCircle2 className="size-4" />
        {empty}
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
