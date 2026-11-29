# ⚠️ 已停用：自建 Kafka broker（生产不再使用）

**2026-09 变更**：DCIM 侧的 Kafka broker 与三个 topic 改由**对方提供**，我方**只消费**。
生产环境不再需要自建 broker，本目录整体退场。

保留原因：作为**自建方案的备份**与**离线/本地测试**用。对方 broker 那条链路若长期不通，
可以随时 `docker compose up -d` 把这套拉起来，作为可用的中转落点（此时消费端要改回指向 `kafka:9092`）。

> 目前**没有任何生产组件依赖本目录**：消费端与 kafka-ui 已迁到
> `deploy/docker-compose.dcim-ingest.yaml`（容器并入 `rz-app-net`，不再需要 `dcim-kafka-net`）。

## 文件说明

| 文件 | 作用 |
|---|---|
| `docker-compose.yaml` | 单节点 KRaft broker（`rz-dcim-kafka`）+ 自动建 topic 的 `kafka-init` + 网络 `dcim-kafka-net` + 数据卷 `kafka_data` |
| `create_topics.sh` | 手工重建三个 topic 的脚本（正常由 `kafka-init` 自动完成）。保留期 30 天 / 3 分区 |
| `client.properties` | Kafka CLI 客户端配置（`SASL_PLAINTEXT` + `PLAIN`，账号 `sspaas`） |
| `kafka_server_jaas.conf` | broker 侧 SASL 用户表 |

服务器上停掉（**不要加 `-v`**，数据卷留着以便回退）：

```bash
cd /opt/rz-ai/deploy/kafka-prod
docker compose down
```

再次启用时：先 `docker compose up -d`（`kafka-init` 会自动补建三个 topic），
再把消费端 `config/.env.production` 的 `KAFKA_BOOTSTRAP_SERVERS` 改回 `kafka:9092`、
`KAFKA_SECURITY_PROTOCOL` 改回 `PLAINTEXT`，并给 `dcim-ingest` 重新挂上 `dcim-kafka-net`。

## 注意

- `client.properties` 与 `kafka_server_jaas.conf` 里是**明文口令**（文档给定的默认值 `sspaas#123`）。
  本目录只在自建方案下使用；对方提供的凭据请放 `deploy/config/.env.production`，不要写进这里。
- 生产不再使用的部分：`docs/dcim/dcim-kafka-deploy-manual.md` 里对应章节已改写为「接入对方 broker」。
