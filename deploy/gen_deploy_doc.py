"""生成部署手册 Word 文档"""
from docx import Document
from docx.shared import Inches, Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import qn
import os

doc = Document()

# ---- 样式 ----
style = doc.styles['Normal']
style.font.name = '微软雅黑'
style.font.size = Pt(10.5)
style.element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
style.paragraph_format.space_after = Pt(6)
style.paragraph_format.line_spacing = 1.5

for level in range(1, 5):
    h = doc.styles[f'Heading {level}']
    h.font.name = '微软雅黑'
    h.element.rPr.rFonts.set(qn('w:eastAsia'), '微软雅黑')
    h.font.color.rgb = RGBColor(0x1A, 0x3C, 0x6E)

# ---- 封面 ----
for _ in range(4):
    doc.add_paragraph('')
title = doc.add_paragraph()
title.alignment = WD_ALIGN_PARAGRAPH.CENTER
run = title.add_run('润泽AI平台')
run.bold = True
run.font.size = Pt(36)
run.font.color.rgb = RGBColor(0x1A, 0x3C, 0x6E)

subtitle = doc.add_paragraph()
subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
run = subtitle.add_run('生产部署手册')
run.font.size = Pt(26)
run.font.color.rgb = RGBColor(0x1A, 0x3C, 0x6E)

doc.add_paragraph('')
info = doc.add_paragraph()
info.alignment = WD_ALIGN_PARAGRAPH.CENTER
info.add_run('版本 1.0  |  2026-06-30').font.size = Pt(12)

doc.add_paragraph('')
info2 = doc.add_paragraph()
info2.alignment = WD_ALIGN_PARAGRAPH.CENTER
info2.add_run('Docker Compose 多容器部署方案').font.size = Pt(12)

doc.add_page_break()

# ---- 目录占位 ----
doc.add_heading('目录', level=1)
doc.add_paragraph('（在 Word 中按 Ctrl+A → F9 刷新目录域）')

# TOC field
from docx.oxml import OxmlElement
p = doc.add_paragraph()
run = p.add_run()
fld = OxmlElement('w:fldChar')
fld.set(qn('w:fldCharType'), 'begin')
run._r.append(fld)
run2 = p.add_run()
instr = OxmlElement('w:instrText')
instr.set(qn('xml:space'), 'preserve')
instr.text = ' TOC \\o "1-3" \\h \\z '
run2._r.append(instr)
run3 = p.add_run()
fld2 = OxmlElement('w:fldChar')
fld2.set(qn('w:fldCharType'), 'separate')
run3._r.append(fld2)
run4 = p.add_run('（请刷新此目录）')
run5 = p.add_run()
fld3 = OxmlElement('w:fldChar')
fld3.set(qn('w:fldCharType'), 'end')
run5._r.append(fld3)

doc.add_page_break()

# ======================================================================
# 第一章
# ======================================================================
doc.add_heading('1. 系统概述', level=1)

doc.add_heading('1.1 平台简介', level=2)
doc.add_paragraph(
    '润泽AI平台是一款面向企业的AI服务平台，提供知识库问答（RAG）、'
    '图片安全隐患检测、消防配置推荐、视频生成等功能。平台采用前后端分离架构，'
    '后端为 FastAPI + Python，前端为 React + TypeScript。'
)

doc.add_heading('1.2 技术栈', level=2)
tech_table = doc.add_table(rows=9, cols=2, style='Light Grid Accent 1')
tech_table.alignment = WD_TABLE_ALIGNMENT.CENTER
tech_data = [
    ('类别', '技术选型'),
    ('后端框架', 'FastAPI (Python 3.11)'),
    ('前端', 'React 19 + TypeScript + Vite'),
    ('数据库', 'MongoDB 7.0'),
    ('缓存', 'Redis 7'),
    ('向量库', 'Milvus 2.4 (Etcd + MinIO)'),
    ('反向代理', 'Nginx 1.27'),
    ('日志监控', 'Loki + Promtail + Grafana'),
    ('容器引擎', 'Docker + Docker Compose'),
]
for i, (k, v) in enumerate(tech_data):
    row = tech_table.rows[i]
    row.cells[0].text = k
    row.cells[1].text = v
    if i == 0:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.runs[0].bold = True

doc.add_heading('1.3 部署规模', level=2)
doc.add_paragraph(
    '目标用户数：5000 人\n'
    '峰值并发：~200 QPS\n'
    '推荐服务器：1 台 8C16G SSD 200GB\n'
    '备份服务器：1 台 4C8G HDD 500GB（可选）'
)

doc.add_page_break()

# ======================================================================
# 第二章
# ======================================================================
doc.add_heading('2. 环境要求', level=1)

doc.add_heading('2.1 操作系统', level=2)
doc.add_paragraph('推荐 Ubuntu 22.04 LTS 或 24.04 LTS (x86_64)\n支持 CentOS 8+ / Rocky Linux 8+')

doc.add_heading('2.2 基础软件', level=2)
sw_table = doc.add_table(rows=5, cols=3, style='Light Grid Accent 1')
sw_table.alignment = WD_TABLE_ALIGNMENT.CENTER
sw_data = [
    ('软件', '版本', '用途'),
    ('Docker', '26.0+', '容器运行时'),
    ('Docker Compose', 'v2.25+', '多容器编排'),
    ('Git', '2.40+', '代码拉取'),
    ('UFW', '内置', '防火墙'),
]
for i, row_data in enumerate(sw_data):
    row = sw_table.rows[i]
    for j, text in enumerate(row_data):
        row.cells[j].text = text
    if i == 0:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.runs[0].bold = True

doc.add_heading('2.3 网络要求', level=2)
doc.add_paragraph(
    '出站规则：允许（拉取镜像、调用外部LLM API）\n'
    '入站规则：80 (HTTP), 443 (HTTPS)\n'
    '内网通信：Docker bridge 网络 (app-net) 内部互通'
)

doc.add_page_break()

# ======================================================================
# 第三章
# ======================================================================
doc.add_heading('3. 部署架构', level=1)

doc.add_heading('3.1 容器拓扑', level=2)
doc.add_paragraph(
    '┌─────────────────────────────────────────────────────┐\n'
    '│                     Internet                        │\n'
    '└────────────────────┬────────────────────────────────┘\n'
    '                     │\n'
    '          ┌──────────▼──────────┐\n'
    '          │  UFW 防火墙          │  仅 80, 443 开放\n'
    '          └──────────┬──────────┘\n'
    '                     │\n'
    '          ┌──────────▼──────────┐\n'
    '          │  Nginx :80 :443     │  TLS + 限流 + 静态文件\n'
    '          └──────┬──────┬───────┘\n'
    '                 │      │\n'
    '     ┌───────────▼──┐ ┌─▼────────────────┐\n'
    '     │ 前端 (静态)   │ │ Backend × 2      │\n'
    '     │ /app/static  │ │ :8000 / :8001    │\n'
    '     └──────────────┘ └──┬───────────────┘\n'
    '                         │\n'
    '     ┌───────────────────┼────────────────────┐\n'
    '     │                   │                    │\n'
    '  ┌──▼───┐  ┌────────▼──┐  ┌────────────▼──┐\n'
    '  │MongoDB│  │  Redis    │  │  Milvus        │\n'
    '  │:27017 │  │  :6379    │  │  :19530        │\n'
    '  └──────┘  └───────────┘  │  etcd  :2379   │\n'
    '                           │  minio :9000    │\n'
    '                           └─────────────────┘\n'
    '     ┌────────────────────────────────────────┐\n'
    '     │  Loki :3100  +  Grafana :3000          │\n'
    '     └────────────────────────────────────────┘'
)

doc.add_heading('3.2 容器清单', level=2)
cont_table = doc.add_table(rows=11, cols=4, style='Light Grid Accent 1')
cont_table.alignment = WD_TABLE_ALIGNMENT.CENTER
cont_data = [
    ('容器', '镜像', '端口', '说明'),
    ('nginx', 'nginx:1.27-alpine', '80, 443', '入口网关'),
    ('backend × 2', '自构建', '8000, 8001', 'API 服务'),
    ('mongodb', 'mongo:7.0', '27017 (内)', '文档数据库'),
    ('redis', 'redis:7-alpine', '6379 (内)', '缓存/会话'),
    ('etcd', 'etcd:v3.5.5', '2379 (内)', 'Milvus 元数据'),
    ('minio', 'minio:latest', '9000 (内)', 'Milvus 对象存储'),
    ('milvus', 'milvus:v2.4.0', '19530 (内)', '向量数据库'),
    ('loki', 'loki:3.0', '3100 (内)', '日志聚合'),
    ('promtail', 'promtail:3.0', '-', '日志采集'),
    ('grafana', 'grafana:11.0', '3000', '监控面板'),
]
for i, row_data in enumerate(cont_data):
    row = cont_table.rows[i]
    for j, text in enumerate(row_data):
        row.cells[j].text = text
    if i == 0:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.runs[0].bold = True

doc.add_page_break()

# ======================================================================
# 第四章 详细部署步骤
# ======================================================================
doc.add_heading('4. 详细部署步骤', level=1)

doc.add_heading('4.1 服务器初始化 (root 执行)', level=2)

steps_41 = [
    ('1. 更新系统',
     'apt update && apt upgrade -y\n'
     'timedatectl set-timezone Asia/Shanghai'),
    ('2. 安装基础工具',
     'apt install -y curl wget git vim htop net-tools ca-certificates'),
    ('3. 配置防火墙',
     'ufw default deny incoming\n'
     'ufw default allow outgoing\n'
     'ufw allow 22/tcp        # SSH\n'
     'ufw allow 80/tcp        # HTTP\n'
     'ufw allow 443/tcp       # HTTPS\n'
     'ufw --force enable\n'
     'ufw status verbose'),
]
for title, cmd in steps_41:
    doc.add_heading(title, level=3)
    doc.add_paragraph(f'命令：\n$ {cmd}').style = doc.styles['Normal']

doc.add_heading('4.2 安装 Docker (root 执行)', level=2)
doc.add_paragraph(
    '# 官方一键安装脚本\n'
    'curl -fsSL https://get.docker.com | bash\n\n'
    '# 启动 Docker\n'
    'systemctl enable docker\n'
    'systemctl start docker\n\n'
    '# 验证\n'
    'docker --version\n'
    'docker compose version\n\n'
    '# 配置 Docker 镜像加速（可选，中国大陆使用）\n'
    'mkdir -p /etc/docker\n'
    'cat > /etc/docker/daemon.json <<EOF\n'
    '{\n'
    '  "registry-mirrors": ["https://docker.1ms.run"]\n'
    '}\n'
    'EOF\n'
    'systemctl restart docker'
)

doc.add_heading('4.3 创建部署目录', level=2)
doc.add_paragraph(
    '# 创建应用目录\n'
    'mkdir -p /opt/rz-ai\n'
    'cd /opt/rz-ai'
)

doc.add_heading('4.4 拉取代码并准备', level=2)
doc.add_paragraph(
    '# 方式一：Git 拉取\n'
    'git clone <your-repo-url> .\n\n'
    '# 方式二：rsync 上传\n'
    'rsync -avz --exclude "node_modules" --exclude "__pycache__" \\\n'
    '  --exclude ".git" ./ user@server:/opt/rz-ai/\n\n'
    '# 构建前端\n'
    'cd web\n'
    'npm install\n'
    'npm run build        # 生成 dist/ 目录\n'
    'cd ..'
)

doc.add_heading('4.5 配置环境变量', level=2)
doc.add_paragraph(
    '编辑 deploy/config/.env.production：\n\n'
    '# 1. 生成 JWT 密钥对\n'
    'openssl genpkey -algorithm RSA -out private.pem -pkeyopt rsa_keygen_bits:2048\n'
    'openssl rsa -pubout -in private.pem -out public.pem\n\n'
    '# 2. 将私钥内容转为单行 (替换换行为 \\n)\n'
    'awk \'{printf "%s\\\\n", $0}\' private.pem\n\n'
    '# 3. 填入 .env.production 对应字段\n'
    '# 4. 生成随机密码\n'
    'openssl rand -base64 32  # MongoDB root密码\n'
    'openssl rand -base64 32  # Redis密码\n'
    'openssl rand -base64 16  # Grafana admin密码\n\n'
    '# 5. 填入 LLM API 密钥和其他必填项'
)

doc.add_heading('4.6 构建并启动', level=2)
doc.add_paragraph(
    '# 进入部署目录\n'
    'cd /opt/rz-ai/deploy\n\n'
    '# 构建后端镜像\n'
    'docker compose build backend\n\n'
    '# 启动所有服务 (后台运行)\n'
    'docker compose up -d\n\n'
    '# 查看启动状态\n'
    'docker compose ps\n\n'
    '# 查看所有容器日志\n'
    'docker compose logs -f --tail=50\n\n'
    '# 等待所有服务 healthy 状态 (约 30-60 秒)\n'
    'watch docker compose ps'
)

doc.add_heading('4.7 初始化 MongoDB', level=2)
doc.add_paragraph(
    '# 创建应用数据库用户\n'
    'docker exec -it rz-ai-mongodb-1 mongosh -u root -p "你的密码" <<EOF\n'
    'use rz_ai_platform\n'
    'db.createUser({\n'
    '  user: "rzai_app",\n'
    '  pwd: "应用密码",\n'
    '  roles: [{ role: "readWrite", db: "rz_ai_platform" }]\n'
    '})\n'
    'EOF\n\n'
    '# 更新 .env.production 中的 MONGO_USER/MONGO_PASSWORD 为应用账户'
)

doc.add_heading('4.8 验证部署', level=2)
doc.add_paragraph(
    '# 1. 健康检查\n'
    'curl http://localhost/api/v1/health\n'
    '# 预期返回: {"status": "ok", ...}\n\n'
    '# 2. 前端访问\n'
    'curl -I http://localhost/\n'
    '# 预期返回: HTTP/1.1 200 OK\n\n'
    '# 3. API 端点\n'
    'curl http://localhost/api/v1/auth/login -X POST \\\n'
    '  -H "Content-Type: application/json" \\\n'
    '  -d \'{"phone": "13800138000", "password": "test"}\'\n\n'
    '# 4. Grafana 监控面板\n'
    'curl http://localhost:3000/\n'
    '# 预期返回: HTTP/1.1 200 OK'
)

doc.add_heading('4.9 配置 HTTPS (Let\'s Encrypt)', level=2)
doc.add_paragraph(
    '# 1. 安装 certbot\n'
    'apt install -y certbot\n\n'
    '# 2. 获取证书 (HTTP-01 challenge)\n'
    'certbot certonly --webroot -w /opt/rz-ai/web/dist \\\n'
    '  -d your-domain.com\n\n'
    '# 3. 证书路径\n'
    '# 证书: /etc/letsencrypt/live/your-domain.com/fullchain.pem\n'
    '# 私钥: /etc/letsencrypt/live/your-domain.com/privkey.pem\n\n'
    '# 4. 更新 nginx.conf 添加 HTTPS server 块 (见附录)\n\n'
    '# 5. 重载 Nginx\n'
    'docker exec rz-ai-nginx-1 nginx -s reload\n\n'
    '# 6. 自动续期 (crontab)\n'
    'echo \'0 3 * * * certbot renew --quiet && docker exec rz-ai-nginx-1 nginx -s reload\' | crontab -'
)

doc.add_heading('4.10 配置自动备份', level=2)
doc.add_paragraph(
    '# 创建备份目录\n'
    'mkdir -p /opt/backups/mongodb\n'
    'mkdir -p /opt/backups/milvus\n\n'
    '# 编辑备份脚本 deploy/scripts/backup.sh\n'
    '# 添加 crontab 定时任务\n'
    'crontab -e\n\n'
    '# 添加以下行 (每日凌晨 3:00)\n'
    '0 3 * * * /opt/rz-ai/deploy/scripts/backup.sh >> /var/log/rz-backup.log 2>&1\n\n'
    '# MongoDB 备份 (mongodump)\n'
    '0 3 * * * docker exec rz-ai-mongodb-1 mongodump --username rzai_app \\\n'
    '  --password "密码" --authenticationDatabase rz_ai_platform \\\n'
    '  --archive=/tmp/mongo_$(date +\\%Y\\%m\\%d).archive && \\\n'
    '  docker cp rz-ai-mongodb-1:/tmp/mongo_$(date +\\%Y\\%m\\%d).archive \\\n'
    '  /opt/backups/mongodb/ && \\\n'
    '  find /opt/backups/mongodb/ -mtime +7 -delete'
)

doc.add_page_break()

# ======================================================================
# 第五章
# ======================================================================
doc.add_heading('5. 各组件配置说明', level=1)

doc.add_heading('5.1 后端服务 (Backend)', level=2)
doc.add_paragraph(
    '容器配置：\n'
    '- replicas: 2 (两个独立容器)\n'
    '- 每个容器 uvicorn --workers 4 = 8 个并发处理 worker\n'
    '- 总并发处理能力：8 个 CPU-bound worker + asyncio 事件循环\n\n'
    '资源预估：\n'
    '- CPU: 每个 worker 约占用 0.3-0.5 核\n'
    '- 内存: 每个容器约 500MB-1GB (含模型)\n'
    '- 总占用: ~2 核 + ~2GB 内存\n\n'
    '环境变量关键项：\n'
    '- WORKERS=4  # 每个容器的工作进程数\n'
    '- MONGO_HOST=mongodb  # Docker 内部 DNS\n'
    '- REDIS_HOST=redis\n'
    '- MILVUS_URI=http://milvus:19530'
)

doc.add_heading('5.2 Nginx 配置说明', level=2)
doc.add_paragraph(
    '限流策略：\n'
    '- API 总限流: 每个 IP 20 req/s，突发 20\n'
    '- 登录接口: 每个 IP 5 req/min，突发 3\n'
    '- 连接限制: 每个 IP 最多 20 并发连接\n\n'
    'SSE 流式支持：\n'
    '- proxy_read_timeout: 300s (5分钟流式响应)\n'
    '- proxy_buffering: off (不缓冲，实时推流)\n\n'
    '前端静态文件：\n'
    '- 静态资源 (.js/.css/.png等) 缓存 30 天\n'
    '- SPA fallback: try_files → /index.html\n'
    '- Gzip 压缩启用'
)

doc.add_heading('5.3 MongoDB', level=2)
doc.add_paragraph(
    '数据库: rz_ai_platform\n'
    '集合: users, roles, permissions, applications, audit_logs,\n'
    '      sessions, messages, knowledge_groups, knowledge, llm_usage\n\n'
    '索引 (自动创建):\n'
    '- users.phone (unique)\n'
    '- sessions.user_id + created_at\n'
    '- messages.session_id + created_at\n'
    '- applications.user_id + requested_roles + status (unique sparse)\n'
    '- knowledge_groups.user_id + group_id (unique)\n\n'
    '连接池: maxPoolSize=50, minPoolSize=5\n'
    '持久化: Docker volume → /data/db'
)

doc.add_heading('5.4 Redis', level=2)
doc.add_paragraph(
    '用途：\n'
    '- Token 黑名单: rz:blacklist:access:{jti}, rz:blacklist:refresh:{jti}\n'
    '- 短信验证码: rz:sms:{phone}, rz:sms_rate:{phone}\n'
    '- RAG 缓存: rz:rag:{key}\n'
    '- RBAC 缓存: rz:rbac:role:{role_id}\n\n'
    '持久化: AOF (appendonly yes)\n'
    '内存预估: 512MB-1GB'
)

doc.add_heading('5.5 Milvus 向量库', level=2)
doc.add_paragraph(
    'Milvus 需要两个依赖服务：\n'
    '- Etcd: 元数据存储 (2379端口)\n'
    '- MinIO: 向量数据对象存储 (9000端口)\n\n'
    'Collection 设计：\n'
    '- dense 向量: bge-m3, dim=1024, index_type=HNSW\n'
    '- sparse 向量: BM25\n'
    '- 混合检索: dense_weight=0.6 + sparse_weight=0.4\n\n'
    '资源预估: 每10万条文档 ~5GB 存储\n'
    '持久化: Docker volumes (etcd_data, minio_data, milvus_data)'
)

doc.add_heading('5.6 日志系统', level=2)
doc.add_paragraph(
    'Loki (日志聚合):\n'
    '- 接收 Promtail 采集的日志\n'
    '- 端口: 3100\n'
    '- 存储: /loki (Docker volume)\n\n'
    'Promtail (日志采集):\n'
    '- 采集 /var/log 系统日志\n'
    '- 采集 Docker 容器日志 (/var/lib/docker/containers)\n'
    '- 标签: job, container_name, host\n\n'
    'Grafana (可视化):\n'
    '- 端口: 3000\n'
    '- 数据源: Loki\n'
    '- 内置 Dashboard: 日志搜索、错误统计'
)

doc.add_page_break()

# ======================================================================
# 第六章
# ======================================================================
doc.add_heading('6. 备份与恢复', level=1)

doc.add_heading('6.1 MongoDB 备份', level=2)
doc.add_paragraph(
    '# 手动备份\n'
    'docker exec rz-ai-mongodb-1 mongodump \\\n'
    '  --username rzai_app --password "密码" \\\n'
    '  --authenticationDatabase rz_ai_platform \\\n'
    '  --archive=/tmp/mongo_backup.$(date +%Y%m%d_%H%M%S).archive\n\n'
    '# 复制到宿主机\n'
    'docker cp rz-ai-mongodb-1:/tmp/mongo_backup.*.archive /opt/backups/mongodb/'
)

doc.add_heading('6.2 MongoDB 恢复', level=2)
doc.add_paragraph(
    '# 恢复\n'
    'docker cp /opt/backups/mongodb/mongo_backup.20260630.archive \\\n'
    '  rz-ai-mongodb-1:/tmp/restore.archive\n\n'
    'docker exec rz-ai-mongodb-1 mongorestore \\\n'
    '  --username rzai_app --password "密码" \\\n'
    '  --authenticationDatabase rz_ai_platform \\\n'
    '  --archive=/tmp/restore.archive --drop'
)

doc.add_heading('6.3 Docker Volume 备份', level=2)
doc.add_paragraph(
    '# 备份所有数据卷\n'
    'docker run --rm \\\n'
    '  -v rz-ai_mongo_data:/data:ro \\\n'
    '  -v /opt/backups:/backup \\\n'
    '  alpine tar czf /backup/mongo_vol_$(date +%Y%m%d).tar.gz -C /data .\n\n'
    '# 同样方式备份 redis_data, milvus_data 等'
)

doc.add_page_break()

# ======================================================================
# 第七章
# ======================================================================
doc.add_heading('7. 运维命令速查', level=1)

doc.add_heading('7.1 服务管理', level=2)
cmd_table = doc.add_table(rows=12, cols=2, style='Light Grid Accent 1')
cmd_table.alignment = WD_TABLE_ALIGNMENT.CENTER
cmds = [
    ('操作', '命令'),
    ('启动所有服务', 'docker compose up -d'),
    ('停止所有服务', 'docker compose stop'),
    ('重启所有服务', 'docker compose restart'),
    ('查看服务状态', 'docker compose ps'),
    ('重建并重启', 'docker compose up -d --build'),
    ('查看后端日志', 'docker compose logs -f backend'),
    ('查看 Nginx 日志', 'docker compose logs -f nginx'),
    ('查看所有日志（最近100行）', 'docker compose logs --tail=100'),
    ('进入容器 shell', 'docker exec -it rz-ai-backend-1 bash'),
    ('重载 Nginx 配置', 'docker exec rz-ai-nginx-1 nginx -s reload'),
    ('清理未使用的镜像/卷', 'docker system prune -a --volumes'),
]
for i, (op, cmd) in enumerate(cmds):
    row = cmd_table.rows[i]
    row.cells[0].text = op
    row.cells[1].text = cmd
    if i == 0:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.runs[0].bold = True

doc.add_heading('7.2 数据库操作', level=2)
doc.add_paragraph(
    '# 连接 MongoDB\n'
    'docker exec -it rz-ai-mongodb-1 mongosh \\\n'
    '  -u rzai_app -p "密码" --authenticationDatabase rz_ai_platform\n\n'
    '# 连接 Redis\n'
    'docker exec -it rz-ai-redis-1 redis-cli -a "密码"\n\n'
    '# Redis 常用命令\n'
    'KEYS rz:*             # 查看所有 key\n'
    'DBSIZE                # key 总数\n'
    'INFO memory           # 内存使用\n\n'
    '# 查看 Milvus Collection\n'
    'pip install pymilvus\n'
    'python -c "\n'
    'from pymilvus import connections, utility\n'
    'connections.connect(host=\"localhost\", port=\"19530\")\n'
    'print(utility.list_collections())\n'
    '"'
)

doc.add_heading('7.3 故障排查', level=2)
doc.add_paragraph(
    '问题：容器无法启动\n'
    '→ docker compose logs <service_name> 查看具体错误\n'
    '→ 检查 .env.production 环境变量是否完整\n\n'
    '问题：502 Bad Gateway\n'
    '→ docker compose ps 检查 backend 是否 healthy\n'
    '→ docker compose logs backend 查看是否有 Python 异常\n\n'
    '问题：MongoDB 连接超时\n'
    '→ 检查 MONGO_HOST 是否为 mongodb (Docker 内部 DNS)\n'
    '→ 检查 mongodb 容器是否 healthy\n\n'
    '问题：Milvus 无法连接\n'
    '→ 等待 etcd 和 minio 先启动 (健康检查通过)\n'
    '→ 有时需要等待 30-60 秒 Milvus 完全就绪\n\n'
    '问题：前端路由 404\n'
    '→ 检查 nginx.conf try_files 是否配置了 fallback 到 index.html\n\n'
    '问题：流式响应中断\n'
    '→ 检查 proxy_read_timeout 是否足够 (建议 ≥ 300s)\n'
    '→ 检查 proxy_buffering 是否为 off'
)

doc.add_page_break()

# ======================================================================
# 第八章
# ======================================================================
doc.add_heading('8. 安全加固', level=1)

doc.add_paragraph(
    '1. 防火墙：仅开放 22、80、443 端口\n'
    '2. SSH：禁用密码登录，使用密钥认证\n'
    '   /etc/ssh/sshd_config:\n'
    '   PasswordAuthentication no\n'
    '   PermitRootLogin prohibit-password\n'
    '3. MongoDB：使用非 root 应用账户，strong password\n'
    '4. Redis：强密码 (openssl rand -base64 32)\n'
    '5. JWT：RSA 2048 密钥对，不硬编码\n'
    '6. HTTPS：Let\'s Encrypt 证书，HTTP 强制跳转 HTTPS\n'
    '7. 日志脱敏：不记录密码、手机号、API Key\n'
    '8. 定期更新：docker compose pull 拉取基础镜像更新\n'
    '9. 备份加密：备份文件 tar.gz 后可用 gpg 加密\n'
    '10. 审计日志：所有操作自动记录到 audit_logs 集合'
)

doc.add_page_break()

# ======================================================================
# 第九章
# ======================================================================
doc.add_heading('9. 升级与回滚', level=1)

doc.add_heading('9.1 常规升级', level=2)
doc.add_paragraph(
    '# 1. 拉取最新代码\n'
    'cd /opt/rz-ai && git pull\n\n'
    '# 2. 构建前端\n'
    'cd web && npm install && npm run build && cd ..\n\n'
    '# 3. 重建后端镜像\n'
    'cd deploy && docker compose build backend\n\n'
    '# 4. 滚动更新 (先启动新容器，再停旧容器)\n'
    'docker compose up -d --no-deps --scale backend=3 backend\n'
    '# 等待新容器 healthy\n'
    'docker compose up -d --no-deps --scale backend=2 backend\n\n'
    '# 5. 验证\n'
    'curl http://localhost/api/v1/health'
)

doc.add_heading('9.2 紧急回滚', level=2)
doc.add_paragraph(
    '# 方式一：使用上一個 Docker 镜像\n'
    'docker tag rz-ai-backend:previous rz-ai-backend:latest\n'
    'docker compose up -d backend\n\n'
    '# 方式二：Git 回退\n'
    'git log --oneline -5       # 找到上一个稳定版本\n'
    'git checkout <commit-hash>\n'
    'docker compose build backend\n'
    'docker compose up -d backend'
)

doc.add_page_break()

# ======================================================================
# 附录
# ======================================================================
doc.add_heading('附录 A: Nginx HTTPS 完整配置', level=1)
doc.add_paragraph(
    '# 在 server { listen 80; } 之后追加以下 server 块:\n\n'
    'server {\n'
    '    listen 443 ssl http2;\n'
    '    server_name your-domain.com;\n\n'
    '    ssl_certificate /etc/letsencrypt/live/your-domain.com/fullchain.pem;\n'
    '    ssl_certificate_key /etc/letsencrypt/live/your-domain.com/privkey.pem;\n'
    '    ssl_protocols TLSv1.2 TLSv1.3;\n'
    '    ssl_ciphers HIGH:!aNULL:!MD5;\n\n'
    '    # 其余 location 配置与 80 端口一致\n'
    '    # ...\n'
    '}\n\n'
    '# HTTP 自动跳转 HTTPS\n'
    'server {\n'
    '    listen 80;\n'
    '    server_name your-domain.com;\n'
    '    return 301 https://$host$request_uri;\n'
    '}'
)

doc.add_heading('附录 B: .env.production 完整模板', level=1)
doc.add_paragraph(
    '# ==================== 服务 ====================\n'
    'HOST=0.0.0.0\nPORT=8000\nWORKERS=4\n\n'
    '# ==================== JWT ====================\n'
    'JWT_PRIVATE_KEY=-----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----\n'
    'JWT_PUBLIC_KEY=-----BEGIN PUBLIC KEY-----\\n...\\n-----END PUBLIC KEY-----\n\n'
    '# ==================== MongoDB ====================\n'
    'MONGO_HOST=mongodb\nMONGO_PORT=27017\nMONGO_USER=rzai_app\n'
    'MONGO_PASSWORD=<应用密码>\nMONGO_DB_NAME=rz_ai_platform\n\n'
    '# ==================== Redis ====================\n'
    'REDIS_HOST=redis\nREDIS_PORT=6379\nREDIS_PASSWORD=<Redis密码>\n\n'
    '# ==================== LLM ====================\n'
    'LLM_BASE_URL=https://your-llm-api.com/v1\nLLM_MODEL=qwen3.5\n'
    'LLM_API_KEY=<密钥>\nVISION_BASE_URL=https://your-llm-api.com/v1\n'
    'VISION_MODEL=qwen3.5-vl\nVISION_API_KEY=<密钥>\n'
    'EMBEDDING_BASE_URL=https://your-llm-api.com/v1\n'
    'EMBEDDING_MODEL=bge-m3\nEMBEDDING_API_KEY=<密钥>\n\n'
    '# ==================== Milvus ====================\n'
    'MILVUS_URI=http://milvus:19530\n\n'
    '# ==================== SMS ====================\n'
    'SMS_DEV_MODE=false\nSMS_ACCESS_KEY=<阿里云AK>\n'
    'SMS_SECRET_KEY=<阿里云SK>\nSMS_TEMPLATE_CODE=SMS_123456\n\n'
    '# ==================== MinerU ====================\n'
    'MINERU_API_BASE=http://mineru:8080\nMINERU_API_TOKEN=<token>\n\n'
    '# ==================== 权限 ====================\n'
    'PERMISSION_OPEN_MODE=false'
)

doc.add_heading('附录 C: Loki 配置参考', level=1)
doc.add_paragraph(
    '# loki-config.yaml\n'
    'auth_enabled: false\n\n'
    'server:\n'
    '  http_listen_port: 3100\n\n'
    'common:\n'
    '  ring:\n'
    '    instance_addr: 0.0.0.0\n'
    '    kvstore:\n'
    '      store: inmemory\n'
    '  replication_factor: 1\n\n'
    'schema_config:\n'
    '  configs:\n'
    '    - from: "2024-01-01"\n'
    '      store: tsdb\n'
    '      object_store: filesystem\n'
    '      schema: v13\n'
    '      index:\n'
    '        prefix: index_\n'
    '        period: 24h\n\n'
    'storage_config:\n'
    '  filesystem:\n'
    '    directory: /loki'
)

doc.add_heading('附录 D: Promtail 配置参考', level=1)
doc.add_paragraph(
    '# promtail-config.yaml\n'
    'server:\n'
    '  http_listen_port: 9080\n'
    '  grpc_listen_port: 0\n\n'
    'clients:\n'
    '  - url: http://loki:3100/loki/api/v1/push\n\n'
    'scrape_configs:\n'
    '  - job_name: docker_containers\n'
    '    docker_sd_configs:\n'
    '      - host: unix:///var/run/docker.sock\n'
    '    relabel_configs:\n'
    '      - source_labels: [__meta_docker_container_name]\n'
    '        target_label: container_name\n'
    '  - job_name: system\n'
    '    static_configs:\n'
    '      - targets: [localhost]\n'
    '        labels:\n'
    '          job: varlogs\n'
    '          __path__: /var/log/*.log'
)

# ---- 保存 ----
output_path = os.path.expanduser('~/Downloads/润泽AI平台-生产部署手册.docx')
doc.save(output_path)
print(f'文档已保存到: {output_path}')
print(f'文件大小: {os.path.getsize(output_path) / 1024:.1f} KB')
