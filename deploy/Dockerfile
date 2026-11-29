# Stage 1: 系统依赖
#
# ⚠️ apt 源用**清华**（不是阿里云）—— 2026-10-07 在服务器上实测同一条网线同一时刻：
#      mirrors.aliyun.com            114 KB/s   ← 一次全量 apt 要 1~2 小时（实测卡了 30 分钟没进展）
#      mirrors.tuna.tsinghua.edu.cn  9.7 MB/s   ← 快 85 倍
#      deb.debian.org                 27 KB/s
#    阿里云那个源在这台机器上极慢，别换回去。改动前先量一下。
#
# ⚠️ `python:3.11-slim` 是**浮动 tag**：上游 10-06 重新发布了一次（新 digest），
#    于是**它后面所有层的缓存全部失效** —— 包括下面这个几百 MB 的 apt 层，必须重下。
#    要避免这种"隔三差五全量重建"，把它钉成 digest（`python:3.11-slim@sha256:...`）
#    或带日期的 tag；代价是失去基础镜像的自动安全更新。见《生产部署手册》的构建说明。
FROM python:3.11-slim AS base
RUN sed -i 's|http://deb.debian.org|http://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0t64 libsm6 libxext6 libxrender1 \
    libgomp1 \
    libpango-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 \
    && rm -rf /var/lib/apt/lists/*
# 对话窗口「讲解视频」（service/agent_video）本地渲染/合成所需：
#   libreoffice-impress: PPT → PDF 的原版渲染（python-pptx 无法还原版式/图表）
#   fonts-noto-cjk:      渲染中文不缺字（缺失会出方框/乱码；LO 找不到字体时**不报错**，
#                        只是把汉字画成空白，所以必须装）
#   fontconfig:          fc-cache/fc-list/fc-match（缓存字体 + 运维排查用）
#   ffmpeg / ffprobe:    图片+音频 → MP4 合成（含探测音频时长）
# 注：apt 源与上面一致（清华）；这一层把镜像撑大 300~500MB，所以它是**最该被缓存住**的层 ——
#     一旦基础镜像漂移导致它重跑，就是几分钟到几小时的区别（实测过）。
RUN sed -i 's|http://deb.debian.org|http://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-impress fonts-noto-cjk fontconfig ffmpeg \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app

# Stage 2: Python 依赖
FROM base AS deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple
# matplotlib 字体**列表**缓存：缓存缺失时 `import matplotlib` 会调 `fc-list` 现场生成，
# 而沙箱禁子进程 → 整个出图链路崩（2026-10-19 事故：容器重建后全部报告失败）。
# 构建期（无沙箱、fontconfig 可用）预生成，并把 MPLCONFIGDIR 固定到镜像内路径；
# 运行期只读缓存，不再触发 fc-list。
RUN MPLCONFIGDIR=/app/.mplconfig python -c "import matplotlib.font_manager"

# Stage 3: 生产镜像
FROM deps AS prod
ENV MPLCONFIGDIR=/app/.mplconfig
# 自带中文字体（文泉驿微米黑，已进 git）放进 fontconfig **默认会扫描的目录**，
# 让 soffice 用标准方式找到它——不塞 FONTCONFIG_FILE（那是替换语义，会丢系统规则）。
# 单列这一层放在大 COPY 之前：字体不变时该层命中缓存，且文件缺失会让构建**当场失败**。
COPY assets/fonts/wqy-microhei.ttc /usr/share/fonts/truetype/wqy/
RUN fc-cache -fv
COPY . /app
RUN mkdir -p /app/uploads /app/embedded /app/videos

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "from urllib.request import urlopen; urlopen('http://localhost:8000/api/v1/health')"

EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4"]
