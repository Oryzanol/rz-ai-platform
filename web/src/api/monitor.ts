import client from './client';

export type MonitorStatus = 'ok' | 'watch' | 'warn' | 'error' | 'unknown';

export interface MonitorCard {
  key: string;
  label: string;
  value: number | string | null;
  unit: string;
  status: MonitorStatus;
  hint: string;
}

export interface MonitorColumn {
  key: string;
  label: string;
}

export interface MonitorTable {
  key: string;
  title: string;
  columns: MonitorColumn[];
  rows: Record<string, string | number | null>[];
}

export interface MonitorListItem {
  time?: string;
  thread?: string;
  park?: string;
  rows?: number;
  duration_s?: number | null;
  duration_ms?: number;
  text?: string;
  service?: string;
  level?: string;
  type?: string;
  channel?: string;
  outcome?: 'ok' | 'fail' | string;
  call_kind?: string;
}

export interface MonitorList {
  key: string;
  title: string;
  items: MonitorListItem[];
}

export interface MonitorServiceItem {
  id: string;
  name: string;
  collector: string;
  status: MonitorStatus;
  collect_mode: string | null;
  refresh_seconds?: number;
}

export interface MonitorServiceList {
  collect_mode: string;
  refresh_seconds: number;
  kpi_refresh_seconds?: number;
  window_seconds: number;
  error_list_hours?: number;
  error_retain_days?: number;
  services: MonitorServiceItem[];
}

export interface MonitorErrorDay {
  date: string;
  count: number;
  collect_fail: number;
  today: boolean;
}

export interface MonitorDayErrors {
  service_id: string;
  date: string;
  today: boolean;
  count: number;
  items: MonitorListItem[];
}

export interface MonitorChartPoint {
  t: string;
  ts: string;
  v: number;
}

export interface MonitorChart {
  key: string;
  label: string;
  unit: string;
  color: string;
  points: MonitorChartPoint[];
}

export interface MonitorMetrics {
  status: MonitorStatus;
  collect_mode: string;
  configured_mode: string;
  collected_at: string;
  refresh_seconds: number;
  window_seconds: number;
  error_list_hours?: number;
  error_retain_days?: number;
  error: string | null;
  service: { id: string; name: string; collector: string };
  cards: MonitorCard[];
  tables: MonitorTable[];
  lists: MonitorList[];
  charts?: MonitorChart[];
  error_days?: MonitorErrorDay[];
  error_days_by_channel?: Record<string, MonitorErrorDay[]> | null;
  summary: Record<string, number | string | null>;
  log_lines: number;
}

export async function listMonitorServices(): Promise<MonitorServiceList> {
  const { data } = await client.get<MonitorServiceList>('/monitor/services');
  return data;
}

export async function getMonitorMetrics(serviceId: string): Promise<MonitorMetrics> {
  const { data } = await client.get<MonitorMetrics>(`/monitor/services/${serviceId}/metrics`, {
    timeout: 15000,
  });
  return data;
}

export async function getMonitorDayErrors(
  serviceId: string, date: string, channel?: string,
): Promise<MonitorDayErrors> {
  const { data } = await client.get<MonitorDayErrors>(`/monitor/services/${serviceId}/errors`, {
    params: channel ? { date, channel } : { date },
    timeout: 15000,
  });
  return data;
}
