import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, ChevronDown, FileText, RefreshCw } from 'lucide-react';
import { PlatformShell } from '@/components/platform-shell';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { cn } from '@/lib/utils';
import {
  getMonitorDayErrors, getMonitorMetrics, listMonitorServices,
  type MonitorErrorDay, type MonitorListItem, type MonitorMetrics,
  type MonitorServiceItem, type MonitorStatus, type MonitorTable,
} from '@/api/monitor';
import { QwenMonitorPanel } from '@/pages/QwenMonitorPanel';
import { RagDepsMonitorPanel, type RagChannel } from '@/pages/RagDepsMonitorPanel';

const STATUS_LABEL: Record<MonitorStatus, string> = {
  ok: '正常', watch: '关注', warn: '预警', error: '采集失败', unknown: '尚未采集',
};

const STATUS_BADGE: Record<MonitorStatus, 'success' | 'warning' | 'destructive' | 'outline'> = {
  ok: 'success', watch: 'warning', warn: 'destructive', error: 'destructive', unknown: 'outline',
};

const STATUS_DOT: Record<MonitorStatus, string> = {
  ok: 'bg-success',
  watch: 'bg-destructive',
  warn: 'bg-destructive',
  error: 'bg-destructive',
  unknown: 'bg-muted-foreground/50',
};

const MONITOR_TABS = [
  { id: 'dcim-ingest', name: 'DCIM监控' },
  { id: 'qwen35', name: 'Qwen3.5监控' },
  { id: 'rag-deps', name: '检索与解析' },
] as const;

const QWEN_CHANNELS = [
  { id: 'platform', name: '平台调用' },
  { id: 'gateway', name: '网关调用' },
] as const;

const RAG_CHANNELS = [
  { id: 'embedding', name: 'Embedding' },
  { id: 'reranker', name: 'Reranker' },
  { id: 'mineru', name: 'MinerU' },
] as const;

function ragChannel(value: string): RagChannel {
  if (value === 'reranker' || value === 'mineru') return value;
  return 'embedding';
}

function formatTrend(n: number): string {
  if (n > 0) return `+${n.toLocaleString()}`;
  return n.toLocaleString();
}

function formatCell(key: string, value: string | number | null | undefined): string {
  if (value == null || value === '') return '—';
  if (key === 'trend') return formatTrend(Number(value));
  if (typeof value === 'number' || (typeof value === 'string' && value !== '' && !Number.isNaN(Number(value)) && key !== 'park')) {
    return Number(value).toLocaleString();
  }
  return String(value);
}

export default function MonitorPage() {
  const [services, setServices] = useState<MonitorServiceItem[]>([]);
  const [activeId, setActiveId] = useState('dcim-ingest');
  const [metrics, setMetrics] = useState<MonitorMetrics | null>(null);
  const [configuredMode, setConfiguredMode] = useState('');
  const [refreshSeconds, setRefreshSeconds] = useState(30);
  const [retainDays, setRetainDays] = useState(30);
  const [openDate, setOpenDate] = useState<string | null>(null);
  const openDateRef = useRef<string | null>(null);
  const [logChannel, setLogChannel] = useState('platform');
  const logChannelRef = useRef('platform');
  const [dayItems, setDayItems] = useState<MonitorListItem[]>([]);
  const [dayLoading, setDayLoading] = useState(false);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');

  const loadDay = useCallback(async (sid: string, date: string, silent = false) => {
    if (!sid || !date) {
      setDayItems([]);
      return;
    }
    if (!silent) setDayLoading(true);
    try {
      const channel = sid === 'qwen35' || sid === 'rag-deps' ? logChannel : undefined;
      const data = await getMonitorDayErrors(sid, date, channel);
      setDayItems(data.items || []);
    } catch {
      if (!silent) setDayItems([]);
    } finally {
      if (!silent) setDayLoading(false);
    }
  }, [logChannel]);

  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      const listing = await listMonitorServices();
      setServices(listing.services);
      setConfiguredMode(listing.collect_mode);
      setRetainDays(listing.error_retain_days || 30);
      const sid = MONITOR_TABS.some((tab) => tab.id === activeId)
        ? activeId
        : (listing.services[0]?.id || MONITOR_TABS[0].id);
      if (sid && sid !== activeId) setActiveId(sid);
      const tabRefresh = listing.services.find((s) => s.id === sid)?.refresh_seconds
        || listing.refresh_seconds
        || 30;
      setRefreshSeconds(tabRefresh);
      if (!listing.services.some((s) => s.id === sid)) {
        setMetrics(null);
        setError('');
        setDayItems([]);
        return;
      }
      const data = await getMonitorMetrics(sid);
      setMetrics(data);
      setRefreshSeconds(data.refresh_seconds || tabRefresh);
      setRetainDays(data.error_retain_days || listing.error_retain_days || 30);
      setError(data.error || '');
      const days = (sid === 'qwen35' || sid === 'rag-deps')
        ? (data.error_days_by_channel?.[logChannel] || data.error_days || [])
        : (data.error_days || []);
      const today = days.find((d) => d.today)?.date || days[0]?.date || '';
      const current = openDateRef.current;
      let nextOpen = current;
      if (current === null) nextOpen = today;
      else if (current && !days.some((d) => d.date === current)) nextOpen = today;
      openDateRef.current = nextOpen;
      if (nextOpen !== current) setOpenDate(nextOpen);
      if (nextOpen) await loadDay(sid, nextOpen, nextOpen === current && current !== null);
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : '监控数据加载失败');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [activeId, loadDay, logChannel]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    const timer = window.setInterval(() => { void load(); }, refreshSeconds * 1000);
    return () => window.clearInterval(timer);
  }, [load, refreshSeconds]);

  const parkTable = metrics?.tables.find((t) => t.key === 'park_lag');
  const isDcim = activeId === 'dcim-ingest';
  const isQwen = activeId === 'qwen35';
  const isRag = activeId === 'rag-deps';
  const hasChannels = isQwen || isRag;
  const channelTabs = isRag ? RAG_CHANNELS : QWEN_CHANNELS;
  const errorDays = hasChannels
    ? (metrics?.error_days_by_channel?.[logChannel] || [])
    : (metrics?.error_days || []);
  const todayCount = hasChannels
    ? Number(errorDays.find((d) => d.today)?.count || 0)
    : Number(metrics?.summary.error_count || 0);
  const retainCount = hasChannels
    ? errorDays.reduce((sum, day) => sum + Number(day.count || 0), 0)
    : Number(metrics?.summary.error_retain_count || 0);
  const modeLabel = metrics?.collect_mode || configuredMode || '—';

  const lagTotal = useMemo(() => {
    const rows = parkTable?.rows || [];
    return rows.reduce((sum, row) => sum + Number(row.lag || 0), 0);
  }, [parkTable]);

  const lagTrend = useMemo(() => {
    const rows = parkTable?.rows || [];
    return rows.reduce((sum, row) => sum + Number(row.trend || 0), 0);
  }, [parkTable]);

  const overall: MonitorStatus = error || metrics?.status === 'error'
    ? 'error'
    : (isQwen || isRag)
      ? (metrics?.status || 'unknown')
      : todayCount > 0 || lagTrend > 0
        ? 'warn'
        : metrics
          ? 'ok'
          : 'unknown';

  const tabStatus = (tabId: string): MonitorStatus => {
    if (tabId === activeId) return overall;
    return services.find((s) => s.id === tabId)?.status || 'unknown';
  };

  const toggleDay = (date: string) => {
    const next = openDate === date ? '' : date;
    openDateRef.current = next;
    setOpenDate(next);
    if (next) void loadDay(activeId, next);
    else setDayItems([]);
  };

  return (
    <PlatformShell
      title="系统监控"
      description="监控本平台系统状态与服务日志"
      actions={(
        <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void load()}>
          <RefreshCw className={cn('size-4', refreshing && 'animate-spin')} />
          刷新
        </Button>
      )}
    >
      <div className="space-y-4">
        <div>
          <div className="flex flex-wrap items-center gap-5">
            {MONITOR_TABS.map((tab) => {
              const status = tabStatus(tab.id);
              const active = tab.id === activeId;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => {
                    setActiveId(tab.id);
                    openDateRef.current = null;
                    setOpenDate(null);
                    setDayItems([]);
                    setMetrics(null);
                    setError('');
                    const nextChannel = tab.id === 'rag-deps' ? 'embedding' : 'platform';
                    logChannelRef.current = nextChannel;
                    setLogChannel(nextChannel);
                  }}
                  className={cn(
                    'relative inline-flex items-center gap-1.5 pb-2 text-sm transition-colors',
                    active
                      ? 'font-semibold text-foreground'
                      : 'font-normal text-muted-foreground hover:text-foreground',
                  )}
                >
                  <span className={cn('size-1.5 rounded-full', STATUS_DOT[status])} />
                  {tab.name}
                  {active && (
                    <span className="absolute inset-x-0 -bottom-px h-0.5 rounded-full bg-primary" />
                  )}
                </button>
              );
            })}
          </div>
          {(isDcim || isQwen || isRag) && (
            <div className="mt-3 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant={STATUS_BADGE[overall]}>{STATUS_LABEL[overall]}</Badge>
                <Badge variant="outline">采集 {modeLabel}</Badge>
                {metrics?.configured_mode && metrics.configured_mode !== metrics.collect_mode && (
                  <Badge variant="outline">配置 {metrics.configured_mode}</Badge>
                )}
              </div>
              <p className="mt-1 text-xs text-muted-foreground">
                {metrics?.collected_at
                  ? `最近采集 ${metrics.collected_at}（北京时间）`
                  : '等待后台首次采集…'}
                {metrics && isDcim && (
                  <>
                    {' · '}窗口 {metrics.window_seconds}s
                    {' · '}lag 合计 {lagTotal.toLocaleString()}
                    {' · '}今日错误 {todayCount}
                    {' · '}近 {retainDays} 天 {retainCount}
                  </>
                )}
                {metrics && (isQwen || isRag) && (
                  <>
                    {' · '}今日失败 {todayCount}
                    {' · '}近 {retainDays} 天 {retainCount}
                  </>
                )}
              </p>
            </div>
          )}
        </div>

        {error && (
          <div className="flex items-start gap-2 rounded-xl border border-destructive/30 bg-destructive/8 px-3 py-2 text-sm text-destructive">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {(isDcim || isQwen || isRag) && (
          <div className="grid gap-4 xl:grid-cols-5">
            {isDcim && (
              <Card className="xl:col-span-3 overflow-hidden">
                <CardHeader className="pb-3">
                  <CardTitle>各园区 real lag</CardTitle>
                </CardHeader>
                <CardContent className="px-0 pb-0">
                  <ParkLagTable table={parkTable} loading={loading && !metrics} />
                </CardContent>
              </Card>
            )}
            {isQwen && (
              <QwenMonitorPanel metrics={metrics} loading={loading && !metrics} />
            )}
            {isRag && (
              <RagDepsMonitorPanel
                metrics={metrics}
                loading={loading && !metrics}
                channel={ragChannel(logChannel)}
                onChannelChange={(next) => {
                  logChannelRef.current = next;
                  setLogChannel(next);
                  openDateRef.current = null;
                  setOpenDate(null);
                }}
              />
            )}
            <Card className="xl:col-span-2 overflow-hidden">
              <CardHeader className="pb-3">
                <CardTitle>日志统计</CardTitle>
                <p className="text-xs text-muted-foreground">统计近 {retainDays} 天错误日志</p>
                {hasChannels && (
                  <div className="flex flex-wrap items-center gap-4 pt-1">
                    {channelTabs.map((tab) => (
                      <button
                        key={tab.id}
                        type="button"
                        onClick={() => {
                          logChannelRef.current = tab.id;
                          setLogChannel(tab.id);
                          openDateRef.current = null;
                          setOpenDate(null);
                        }}
                        className={cn(
                          'relative pb-1 text-sm',
                          logChannel === tab.id ? 'font-semibold text-foreground' : 'text-muted-foreground',
                        )}
                      >
                        {tab.name}
                      </button>
                    ))}
                  </div>
                )}
              </CardHeader>
              <CardContent className="px-4 pb-3">
                <LogStats
                  days={errorDays}
                  openDate={openDate || ''}
                  items={dayItems}
                  loading={loading && !metrics}
                  dayLoading={dayLoading}
                  retainDays={retainDays}
                  onToggle={toggleDay}
                />
              </CardContent>
            </Card>
          </div>
        )}
      </div>
    </PlatformShell>
  );
}

function ParkLagTable({ table, loading }: { table?: MonitorTable; loading: boolean }) {
  const rows = table?.rows || [];
  const columns = table?.columns || [];
  if (loading) return <EmptyHint text="正在读取各园区 lag…" />;
  if (!rows.length) return <EmptyHint text="还没有可用的 real lag 快照" />;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
          <tr>
            {columns.map((col) => (
              <th key={col.key} className="px-4 py-2 font-medium">{col.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const trend = Number(row.trend || 0);
            return (
              <tr key={String(row.park)} className="border-t border-border/70">
                {columns.map((col) => (
                  <td
                    key={col.key}
                    className={cn(
                      'px-4 py-2.5',
                      col.key === 'park' ? 'font-medium' : 'tabular-nums',
                      col.key === 'trend' && (trend > 0 ? 'text-destructive' : 'text-success'),
                    )}
                  >
                    {formatCell(col.key, row[col.key])}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function LogStats({
  days, openDate, items, loading, dayLoading, retainDays, onToggle,
}: {
  days: MonitorErrorDay[];
  openDate: string;
  items: MonitorListItem[];
  loading: boolean;
  dayLoading: boolean;
  retainDays: number;
  onToggle: (date: string) => void;
}) {
  if (loading) return <EmptyHint text="正在读取日志统计…" />;
  if (!days.length) {
    return (
      <div className="flex items-center gap-2 py-2 text-sm text-success">
        <CheckCircle2 className="size-4" />
        近 {retainDays} 天还没有入库的错误日志
      </div>
    );
  }
  return (
    <ul className="max-h-[640px] divide-y divide-border/60 overflow-auto">
      {days.map((day) => {
        const open = openDate === day.date;
        return (
          <li key={day.date} className="py-1">
            <button
              type="button"
              onClick={() => onToggle(day.date)}
              className="flex w-full items-center gap-2 py-1.5 text-left"
            >
              <ChevronDown className={cn('size-3.5 shrink-0 text-muted-foreground transition-transform', open ? '' : '-rotate-90')} />
              <FileText className="size-3.5 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate text-sm font-medium">{day.date}</span>
              {day.today && <span className="text-[11px] text-primary">今天</span>}
              <span className="text-xs tabular-nums text-muted-foreground">{day.count} 条</span>
              {day.collect_fail > 0 && (
                <span className="text-[11px] text-muted-foreground">含采集失败</span>
              )}
            </button>
            {open && (
              <DayErrorList items={items} loading={dayLoading} date={day.date} />
            )}
          </li>
        );
      })}
    </ul>
  );
}

function DayErrorList({ items, loading, date }: { items: MonitorListItem[]; loading: boolean; date: string }) {
  if (loading) return <p className="pb-2 pl-6 text-xs text-muted-foreground">正在读取 {date} …</p>;
  if (!items.length) {
    return (
      <div className="flex items-center gap-2 pb-2 pl-6 text-xs text-success">
        <CheckCircle2 className="size-3.5" />
        当天没有错误记录
      </div>
    );
  }
  return (
    <ul className="mb-1 max-h-[420px] overflow-auto pl-6">
      {items.map((item, idx) => (
        <li key={`${item.time}-${item.thread}-${idx}`} className="py-1">
          <p className="text-[11px] leading-4 text-muted-foreground">
            {item.time} {item.thread} {item.type ? `· ${item.type}` : ''} {item.level ? `· ${item.level}` : ''}
          </p>
          <p className="text-xs leading-5 text-foreground">{item.text}</p>
        </li>
      ))}
    </ul>
  );
}

function EmptyHint({ text }: { text: string }) {
  return <p className="px-4 py-8 text-center text-sm text-muted-foreground">{text}</p>;
}
