import client from './client';

export async function getFeishuRiskStatus() {
  const { data } = await client.get('/feishu-risk/status');
  return data.data as { lark_risk_bound: boolean; lark_risk_name: string };
}

export async function connectFeishuRisk() {
  const { data } = await client.post('/feishu-risk/connect');
  return data.data as { code: string; instruction: string };
}

export async function unbindFeishuRisk() {
  const { data } = await client.post('/feishu-risk/unbind');
  return data;
}
