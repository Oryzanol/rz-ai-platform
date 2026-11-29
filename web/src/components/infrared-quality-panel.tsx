import { useCallback, useEffect, useRef, useState } from 'react';
import { ScanEye } from 'lucide-react';
import { ComplianceMetric, ComplianceTile, ComplianceTileSkeleton } from '@/components/compliance-tile';
import { COUNT_ORDER, InfraredQualityBoard } from '@/components/infrared-quality-board';
import {
  getInfraredQualityTasks,
  type InfraredQualityOverview,
} from '@/api/scheduledTasks';

/** 「已检测/未检测」以任务文档为准；轮询只在有租约时进行，后端释放即停。 */
const POLL_INTERVAL = 3000;

export function InfraredQualityPanel() {
  const [data, setData] = useState<InfraredQualityOverview | null>(null);
  const [deptId, setDeptId] = useState('');
  const [open, setOpen] = useState(false);
  // 首屏取数完成后再决定渲染卡片 / 骨架，避免「空白 → 卡片蹦出」
  const [settled, setSettled] = useState(false);
  // 任务列表要走 mgmt 上游（缓存 10 分钟，过期首拉数秒）→ 卡片首屏不拉，
  // 只取 Mongo 侧摘要；点开看板才拉全量并显示「正在拉取任务列表…」。
  const [tasksLoaded, setTasksLoaded] = useState(false);
  const [loadingTasks, setLoadingTasks] = useState(false);
  const deptRef = useRef('');

  const apply = useCallback(async (
    withTasks: boolean,
    opts: { refresh?: boolean; silent?: boolean } = {},
  ) => {
    if (withTasks && !opts.silent) setLoadingTasks(true);
    try {
      const next = await getInfraredQualityTasks(
        deptRef.current, opts.refresh ?? false, withTasks);
      setData(next);
      if (!deptRef.current && next.dept?.dept_id) {
        deptRef.current = next.dept.dept_id;
        setDeptId(next.dept.dept_id);
      }
      if (withTasks) setTasksLoaded(true);
    } catch {
      // 面板是附加信息，取不到不打断合规页
    } finally {
      if (withTasks && !opts.silent) setLoadingTasks(false);
      if (!opts.silent) setSettled(true);
    }
  }, []);

  // 首屏只取摘要（不碰上游任务列表）
  useEffect(() => { void apply(false); }, [apply]);

  // 有租约时轮询：任务已加载就一起刷新，否则只刷摘要；静默不高亮骨架
  useEffect(() => {
    if (!data?.running) return;
    const timer = window.setInterval(
      () => { void apply(tasksLoaded, { silent: true }); }, POLL_INTERVAL);
    return () => window.clearInterval(timer);
  }, [data?.running, tasksLoaded, apply]);

  const onOpen = () => {
    setOpen(true);
    if (!tasksLoaded) void apply(true);
  };

  const onDeptChange = (id: string) => {
    deptRef.current = id;
    setDeptId(id);
    void apply(true);
  };

  if (!settled) {
    return <ComplianceTileSkeleton icon={ScanEye} tone="bg-chart-1/15 text-chart-1"
      title="红外巡检图片质量" cadence="按任务" />;
  }
  if (!data?.enabled) return null;

  const pending = data.tasks.filter((t) => !t.checked_at && t.status !== 1).length;
  const running = data.running;
  const progress = data.progress;
  const pct = progress && progress.total > 0
    ? Math.round((progress.done / progress.total) * 100) : 0;
  const latest = data.latest_run;
  const counts = latest?.counts;

  // 一句语境：运行中给进度；其余给检查范围（部门数），不点名某个部门（部门在看板里选）
  const deptCount = data.departments.length;
  const summary = running
    ? `正在检测 · ${progress && progress.total > 0
      ? `${pct}%（${progress.done}/${progress.total}）` : '准备中'}`
      + (progress?.current ? ` · ${progress.current}` : '')
    : deptCount ? `${deptCount} 个部门 · 按巡检任务检测` : '按巡检任务检测';

  // 四档判定计数：色表与看板同一份（COUNT_ORDER），0 值照常显示
  const metrics = !running && latest
    ? COUNT_ORDER.map(({ key, label, chip }) => (
      <ComplianceMetric key={key} label={label} value={counts?.[key] ?? 0} cls={chip} />
    ))
    : undefined;

  const metaText = tasksLoaded
    ? `${data.tasks.length} 个任务 · 待检测 ${pending}`
      + (!running && latest?.status === 'failed' ? ' · 最近一次检测失败' : '')
    : '打开看板加载任务列表';

  return (
    <>
      <ComplianceTile
        icon={ScanEye}
        tone="bg-chart-1/15 text-chart-1"
        title="红外巡检图片质量"
        cadence="按任务"
        summary={summary}
        metrics={metrics}
        meta={metaText}
        onClick={onOpen}
      />

      {open && (
        <InfraredQualityBoard
          data={data}
          deptId={deptId}
          onDeptChange={onDeptChange}
          running={running}
          loading={loadingTasks}
          onClose={() => setOpen(false)}
          onRefresh={() => void apply(true, { refresh: true })}
        />
      )}
    </>
  );
}
