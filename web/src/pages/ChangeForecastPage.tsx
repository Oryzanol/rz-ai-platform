import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { CalendarRange, Download, Loader2, RefreshCw, SlidersHorizontal, X } from 'lucide-react';
import { PlatformShell } from '@/components/platform-shell';
import { BoardHeader } from '@/components/board-header';
import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Select } from '@/components/ui/select';
import { cn } from '@/lib/utils';
import { downloadArtifact } from '@/lib/artifact-download';
import {
  changeForecastExportUrl, generateChangeForecast, getChangeForecast,
  type ChangeForecastSnapshot,
} from '@/api/scheduledTasks';

const COLUMNS = ['园区', '数据中心', '工单号', '维护事项', '变更类型', '变更等级', '阶段', '专业', '计划开始', '计划结束'];
const PAGE_SIZE = 20;

/** 拍平后的一行（园区/数据中心从分组层级注入）。 */
interface FlatRow {
  park: string;
  dc: string;
  ticketNo: string;
  projectName: string;
  modifyType: string;
  level: string;
  stage: string;
  specialty: string;
  scheduledStart: string;
  scheduledEnd: string;
}

/** 本地日期 → `YYYY-MM-DD`（不能用 `toISOString()`：UTC 会让东八区平移到前一天）。 */
function dayStr(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** 拍平 parks→dcs→items，注入园区/数据中心。 */
function flatten(snapshot: ChangeForecastSnapshot | null): FlatRow[] {
  const rows: FlatRow[] = [];
  for (const park of snapshot?.parks || []) {
    for (const dc of park.dcs || []) {
      for (const it of dc.items || []) {
        rows.push({
          park: park.park || '未标注',
          dc: dc.dc || '未标注',
          ticketNo: it.ticketNo,
          projectName: it.projectName,
          modifyType: it.modifyType,
          level: it.level,
          stage: it.stage,
          specialty: it.specialty,
          scheduledStart: it.scheduledStart,
          scheduledEnd: it.scheduledEnd,
        });
      }
    }
  }
  return rows;
}

/** 去重 + 排序（空值归「未标注」仍保留可选）。 */
function distinct(values: string[]): string[] {
  return Array.from(new Set(values.filter(Boolean))).sort((a, b) => a.localeCompare(b, 'zh-CN'));
}

/** 计划窗口是否覆盖所选日（跨天进行中亦算；结束空时按开始当天）。与后端 filter_day 同口径。 */
function coversDay(r: FlatRow, day: string): boolean {
  const s = r.scheduledStart.slice(0, 10);
  if (!s || s > day) return false;
  const e = r.scheduledEnd.slice(0, 10);
  return e ? e >= day : s === day;
}

/** 由快照窗口起止日逐日生成 `YYYY-MM-DD` 清单（本地时间，避免 UTC 平移）。 */
function buildDays(start: string, end: string): string[] {
  if (!start || !end) return [];
  const out: string[] = [];
  const cur = new Date(`${start}T00:00:00`);
  const last = new Date(`${end}T00:00:00`);
  while (cur <= last) {
    out.push(dayStr(cur));
    cur.setDate(cur.getDate() + 1);
  }
  return out;
}

/** 一个筛选下拉（带「全部」）。 */
function FilterSelect({
  label, value, options, onChange, disabled = false,
}: {
  label: string;
  value: string;
  options: string[];
  onChange: (v: string) => void;
  disabled?: boolean;
}) {
  const active = value !== '';
  return (
    <label className={cn('flex items-center gap-1.5 text-sm', disabled && 'opacity-60')}>
      <span className={cn('whitespace-nowrap', active ? 'text-foreground' : 'text-muted-foreground')}>
        {label}
      </span>
      <Select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        className={cn(
          'h-8 min-w-[6.5rem]',
          active && 'border-primary/50 bg-primary/5 font-medium text-primary',
        )}
      >
        <option value="">全部</option>
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </Select>
    </label>
  );
}

export default function ChangeForecastPage() {
  const navigate = useNavigate();
  const [snapshot, setSnapshot] = useState<ChangeForecastSnapshot | null>(null);
  const [note, setNote] = useState('');
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState('');
  const [page, setPage] = useState(1);
  const [selectedDay, setSelectedDay] = useState('');

  const [fPark, setFPark] = useState('');
  const [fDc, setFDc] = useState('');
  const [fStage, setFStage] = useState('');
  const [fSpecialty, setFSpecialty] = useState('');
  const [fType, setFType] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const resp = await getChangeForecast();
      setSnapshot(resp.data);
      setNote(resp.note || '');
    } catch {
      setSnapshot(null);
      setNote('');
      setError('加载失败，请刷新重试');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  // 筛选条件变化、切换日期或快照重新加载时回到第一页
  useEffect(() => {
    setPage(1);
  }, [fPark, fDc, fStage, fSpecialty, fType, snapshot, selectedDay]);

  const generate = async () => {
    setGenerating(true);
    setError('');
    try {
      const data = await generateChangeForecast();
      setSnapshot(data);
      setNote('');
    } catch {
      setError('生成失败：查询综合管理平台可能超时或不可用，请稍后重试');
    } finally {
      setGenerating(false);
    }
  };

  const exportExcel = async () => {
    if (!snapshot || !selectedDay) return;
    setExporting(true);
    setError('');
    try {
      await downloadArtifact(
        changeForecastExportUrl(snapshot.date || '', selectedDay),
        `变更预报_${selectedDay}.xlsx`,
        60000,
      );
    } catch {
      setError('导出失败，请重试');
    } finally {
      setExporting(false);
    }
  };

  const rows = useMemo(() => flatten(snapshot), [snapshot]);

  const dayList = useMemo(
    () => buildDays(snapshot?.start_date || '', snapshot?.end_date || ''),
    [snapshot],
  );

  // 换窗口/重载后把所选日夹回有效范围（默认落到窗口第一天）
  useEffect(() => {
    if (dayList.length && !dayList.includes(selectedDay)) {
      setSelectedDay(dayList[0]);
    }
  }, [dayList, selectedDay]);

  // 每天的计划变更条数（计划窗口覆盖当天）
  const dayCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const d of dayList) {
      counts[d] = rows.reduce((n, r) => (coversDay(r, d) ? n + 1 : n), 0);
    }
    return counts;
  }, [rows, dayList]);

  const dayRows = useMemo(
    () => (selectedDay ? rows.filter((r) => coversDay(r, selectedDay)) : rows),
    [rows, selectedDay],
  );

  // 下拉选项固定取整个窗口（不随所选日变化）；数据中心仅在选了园区后才列该园区
  const parkOptions = useMemo(() => distinct(rows.map((r) => r.park)), [rows]);
  const dcOptions = useMemo(
    () => (fPark ? distinct(rows.filter((r) => r.park === fPark).map((r) => r.dc)) : []),
    [rows, fPark],
  );
  const stageOptions = useMemo(() => distinct(rows.map((r) => r.stage)), [rows]);
  const specialtyOptions = useMemo(() => distinct(rows.map((r) => r.specialty)), [rows]);
  const typeOptions = useMemo(() => distinct(rows.map((r) => r.modifyType)), [rows]);

  const filtered = useMemo(
    () => dayRows.filter((r) =>
      (!fPark || r.park === fPark)
      && (!fDc || r.dc === fDc)
      && (!fStage || r.stage === fStage)
      && (!fSpecialty || r.specialty === fSpecialty)
      && (!fType || r.modifyType === fType)),
    [dayRows, fPark, fDc, fStage, fSpecialty, fType],
  );

  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const safePage = Math.min(page, totalPages);
  const pageRows = filtered.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const onParkChange = (v: string) => {
    setFPark(v);
    if (!v) {
      setFDc('');                       // 园区选「全部」→ 数据中心无可选，清空
    } else if (fDc && !rows.some((r) => r.park === v && r.dc === fDc)) {
      setFDc('');                       // 切换园区后原数据中心不属于该园区 → 清空
    }
  };

  const hasActive = !!(fPark || fDc || fStage || fSpecialty || fType);
  const clearFilters = () => {
    setFPark('');
    setFDc('');
    setFStage('');
    setFSpecialty('');
    setFType('');
  };

  const days = snapshot?.days ?? 7;
  const windowLabel = snapshot?.label || snapshot?.date || '—';

  return (
    <PlatformShell
      title="变更预报"
      description="查综合管理平台变更单，汇总未来 7 天处于实施期 / 等待期、且计划实施窗口覆盖当天的计划变更；可按天切换查看 / 导出；页面只读快照，每小时自动刷新缓存，每天 19:00 推送飞书群（推送仍只取明天）"
    >
      <BoardHeader
        onBack={() => navigate('/ops')}
        crumbs={[
          { label: '日常运维', onClick: () => navigate('/ops') },
          { label: '变更预报' },
        ]}
      />
      <div className="space-y-4">
        {/* Hero 摘要 */}
        <div className="rounded-2xl border border-border bg-card p-4 shadow-sm sm:p-5">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <p className="text-xs font-medium text-muted-foreground">
                未来 {days} 天计划变更 · {windowLabel}
                {snapshot?.generated_at && (
                  <span className="ml-2 text-muted-foreground/70">生成于 {snapshot.generated_at}</span>
                )}
              </p>
              <div className="mt-1 flex items-baseline gap-2">
                <span className="text-4xl font-semibold tracking-tight tabular-nums">
                  {loading ? '—' : (selectedDay ? (dayCounts[selectedDay] ?? 0) : (snapshot?.total ?? 0))}
                </span>
                <span className="text-sm text-muted-foreground">
                  {selectedDay ? `条 · ${selectedDay}` : '条计划变更'}
                </span>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <label className="flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1.5 text-sm">
                <CalendarRange className="size-4 text-muted-foreground" />
                <input
                  type="date"
                  value={selectedDay}
                  min={snapshot?.start_date || undefined}
                  max={snapshot?.end_date || undefined}
                  onChange={(e) => setSelectedDay(e.target.value)}
                  className="bg-transparent text-sm text-foreground tabular-nums outline-none"
                />
              </label>
              <Button size="sm" variant="ghost" disabled={loading} onClick={() => void load()}>
                <RefreshCw className="size-4" /> 刷新
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={loading || generating || exporting || !snapshot || (dayCounts[selectedDay] ?? 0) === 0}
                onClick={() => void exportExcel()}
              >
                {exporting
                  ? <Loader2 className="size-4 animate-spin" />
                  : <Download className="size-4" />}
                导出 Excel
              </Button>
              <Button size="sm" disabled={generating} onClick={() => void generate()}>
                {generating
                  ? <Loader2 className="size-4 animate-spin" />
                  : <CalendarRange className="size-4" />}
                立即生成
              </Button>
            </div>
          </div>
        </div>

        {error && <p className="text-sm text-destructive">{error}</p>}
        {note && !error && (
          <p className="rounded-xl border border-dashed border-border bg-card/60 px-3 py-2 text-xs text-muted-foreground">
            {note}
          </p>
        )}

        {loading ? (
          <div className="flex items-center gap-2 px-1 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" /> 加载中…
          </div>
        ) : !snapshot ? (
          <Card className="flex flex-col items-center gap-3 px-4 py-12 text-center">
            <CalendarRange className="size-8 text-muted-foreground/50" />
            <p className="text-sm text-muted-foreground">
              暂无快照。快照每小时自动刷新、每天 19:00 推送；也可点「立即生成」实时查询一次。
            </p>
            <Button size="sm" disabled={generating} onClick={() => void generate()}>
              {generating ? <Loader2 className="size-4 animate-spin" /> : <CalendarRange className="size-4" />}
              立即生成
            </Button>
          </Card>
        ) : snapshot.total === 0 ? (
          <Card className="px-4 py-12 text-center text-sm text-muted-foreground">
            未来 {days} 天无计划变更。
          </Card>
        ) : (
          <>
            {/* 筛选条：独立置顶 */}
            <Card className="flex flex-wrap items-center gap-x-4 gap-y-2 p-3 sm:px-4">
              <span className="flex items-center gap-1.5 text-sm text-muted-foreground">
                <SlidersHorizontal className="size-4" /> 筛选
              </span>
              <FilterSelect label="园区" value={fPark} options={parkOptions} onChange={onParkChange} />
              <FilterSelect
                label="数据中心"
                value={fDc}
                options={dcOptions}
                onChange={setFDc}
                disabled={!fPark}
              />
              <FilterSelect label="阶段" value={fStage} options={stageOptions} onChange={setFStage} />
              <FilterSelect label="专业" value={fSpecialty} options={specialtyOptions} onChange={setFSpecialty} />
              <FilterSelect label="变更类型" value={fType} options={typeOptions} onChange={setFType} />
              {hasActive && (
                <Button size="xs" variant="ghost" className="text-muted-foreground" onClick={clearFilters}>
                  <X className="size-3.5" /> 清除
                </Button>
              )}
            </Card>

            {/* 明细表：表体独立滚动，分页页脚常驻可见 */}
            <Card className="overflow-hidden p-0">
              {filtered.length === 0 ? (
                <p className="px-4 py-12 text-center text-sm text-muted-foreground">
                  {dayRows.length === 0 ? `${selectedDay} 无计划变更。` : '当前筛选条件无匹配变更。'}
                </p>
              ) : (
                <>
                  <div className="max-h-[60vh] overflow-auto">
                    <table className="w-full min-w-[1300px] border-collapse text-sm">
                      <thead className="sticky top-0 z-10 bg-muted">
                        <tr className="text-xs text-muted-foreground">
                          {COLUMNS.map((c) => (
                            <th key={c} className="whitespace-nowrap px-4 py-2.5 text-left font-medium">{c}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {pageRows.map((r, i) => (
                          <tr key={`${r.park}:${r.dc}:${r.ticketNo}:${i}`}
                            className="border-b border-border/50 last:border-0 even:bg-muted/25 hover:bg-muted/50">
                            <td className="whitespace-nowrap px-4 py-3">{r.park || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3">{r.dc || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3 tabular-nums">{r.ticketNo || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3">
                              <div className="max-w-[480px] truncate" title={r.projectName || ''}>{r.projectName || '—'}</div>
                            </td>
                            <td className="whitespace-nowrap px-4 py-3">{r.modifyType || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3">{r.level || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3">{r.stage || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3">{r.specialty || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3 tabular-nums">{r.scheduledStart || '—'}</td>
                            <td className="whitespace-nowrap px-4 py-3 tabular-nums">{r.scheduledEnd || '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                  {/* 页脚：常驻可见，不必滚到列表底部 */}
                  <div className="flex items-center justify-between gap-2 border-t border-border px-4 py-2.5 text-xs text-muted-foreground">
                    <span className="tabular-nums">共 {filtered.length} 条</span>
                    <div className="flex items-center gap-1">
                      <Button size="xs" variant="outline" disabled={safePage <= 1}
                        onClick={() => setPage(safePage - 1)}>上一页</Button>
                      <span className="px-2 tabular-nums">{safePage} / {totalPages}</span>
                      <Button size="xs" variant="outline" disabled={safePage >= totalPages}
                        onClick={() => setPage(safePage + 1)}>下一页</Button>
                    </div>
                  </div>
                </>
              )}
            </Card>
          </>
        )}
      </div>
    </PlatformShell>
  );
}
