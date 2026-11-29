#!/usr/bin/env bash
# 对话窗口「讲解视频」的依赖预检（在**后端容器内**跑最准）：
#   docker exec -i rz-backend bash -s < deploy/scripts/media_preflight.sh
#   （-i 必需；不用 `bash deploy/scripts/...` 是因为 .dockerignore 排除了 deploy/scripts，
#     镜像里没有这个文件。从标准输入喂脚本，跑的一定是仓库当前这份。）
#
# 检查五件事，缺任何一件都要先修镜像，否则视频链路会在运行时才报错：
#   1) soffice    —— PPT → PDF 的原版渲染（libreoffice-impress）
#   2) ffmpeg/ffprobe —— 图片+音频 → MP4（合成与时长探测）
#   3) LibreOffice 渲染中文 —— **真能渲染出汉字**（fonts-noto-cjk；缺了汉字直接消失）
#   4) 字体文件    —— settings.RZ_CJK_FONT 指向的文件存在（Pillow/沙箱出图共用）
#   5) 端到端烟测  —— 中文图 + 烧一条中文字幕 + 静音 → 真的能出一个 MP4（含 drawtext 滤镜）
set -uo pipefail

fail=0
say() { printf '%-46s %s\n' "$1" "$2"; }

# 1) soffice
if command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1; then
  say "soffice" "OK ($( (soffice --version 2>/dev/null || libreoffice --version 2>/dev/null) | head -1))"
else
  say "soffice" "缺失 → 需 apt install libreoffice-impress"; fail=1
fi

# 2) ffmpeg / ffprobe
for bin in ffmpeg ffprobe; do
  if command -v "$bin" >/dev/null 2>&1; then
    say "$bin" "OK ($("$bin" -version 2>/dev/null | head -1 | cut -c1-40))"
  else
    say "$bin" "缺失 → 需 apt install ffmpeg"; fail=1
  fi
done

# 3) LibreOffice 渲染中文：判据是「LO 真渲染得出汉字」，不是「fc-match 找得到字体」
#    踩过的坑：LO 用自己的 fontconfig，其搜索路径可能为空（macOS 实测为空），
#    于是系统里 fc-match 有中文字体、LO 却把汉字全画成空白 → 用户拿到一段"只有英文"的视频。
#    这里直接跑真链路探针（pptx → soffice → PDF → 光栅化 → 数墨迹）。
if command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1; then
  cjk=$(python - <<'PY'
import asyncio
try:
    from service.agent_video import slides
    ok = asyncio.run(slides.cjk_render_available())
    # 任务侧探针自身出错时按"可用"放行（不误杀线上任务），但预检必须报出来：
    # 对预检而言"没能验证"≠"验证通过"。
    err = getattr(slides, '_CJK_PROBE_ERROR', '')
    print('OK' if ok and not err else ('ERR ' + err[:160] if err else 'NO'))
except Exception as exc:  # noqa: BLE001 - 探针自身出错也要报出来
    print('ERR ' + str(exc)[:160])
PY
)
  case "$cjk" in
    OK) say "中文字体(LibreOffice 真渲染)" "OK" ;;
    NO) say "中文字体(LibreOffice 真渲染)" \
          "缺失 → 需 apt install fonts-noto-cjk && fc-cache -fv，或把中文字体挂进镜像"; fail=1 ;;
    *)  say "中文字体(LibreOffice 真渲染)" "探针失败：$cjk"; fail=1 ;;
  esac
else
  say "中文字体(LibreOffice 真渲染)" "跳过（soffice 未装）"
fi

# 4) 字体文件：文字/大纲路径（Pillow 排版）与数据沙箱出图都靠这个**文件路径**
#    （matplotlib.addfont / ImageFont.truetype 都不走 fontconfig），缺了会静默丢汉字，
#    所以这里按"必须存在"判，不用任何兜底字体。
font=$(python -c 'from config.settings import settings; print(settings.RZ_CJK_FONT)' 2>/dev/null || true)
if [ -n "$font" ] && [ -f "$font" ]; then
  say "字体文件(RZ_CJK_FONT)" "OK ($font)"
else
  say "字体文件(RZ_CJK_FONT)" \
    "缺失（${font:-读不到 settings}）→ assets/fonts/wqy-microhei.ttc 需被 git 跟踪后重建镜像"; fail=1
fi

# 5) 烟测：中文图 + 静音轨 + **烧一条字幕** → MP4。一条命令同时证明三件事：
#    ① Pillow 能用 RZ_CJK_FONT 画出中文（与第 3 条的 LibreOffice 字体是两套来源，都要过）
#    ② ffmpeg 有 drawtext 滤镜且能加载该字体文件（**缺了视频会静默没有字幕**）
#    ③ x264/AAC/封装链路可用
#    字体加载**不设兜底**——原先 try/except 退回 ImageFont.load_default() 会让缺字体时这里
#    照样通过，正是这个假通过让问题漏到了线上。
if [ "$fail" -eq 0 ]; then
  tmp=$(mktemp -d)
  python - "$tmp" <<'PY'
import sys
from PIL import Image, ImageDraw, ImageFont
from config.settings import settings
out = sys.argv[1] + '/slide.png'
img = Image.new('RGB', (1280, 720), 'white')
d = ImageDraw.Draw(img)
font = ImageFont.truetype(settings.RZ_CJK_FONT, 48)   # 缺字体就在这里失败，不兜底
d.text((80, 300), '预检：中文渲染 123', fill='black', font=font)
img.save(out)
print(out)
PY
  if [ ! -f "$tmp/slide.png" ]; then
    # python 报错时 stdout 里是异常回溯，把最后一行带出来，比 ffmpeg 的报错更好定位
    say "烟测(中文图+字幕+静音 → MP4)" "失败：中文图未生成（字体不可用，见上一条）"; fail=1
  elif ffmpeg -y -loglevel error -loop 1 -i "$tmp/slide.png" \
        -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=44100 \
        -t 1 -vf "drawtext=fontfile='$font':text='字幕自检':expansion=none:fontsize=40\
:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=12:x=(w-text_w)/2:y=h-text_h-40" \
        -c:v libx264 -tune stillimage -pix_fmt yuv420p -r 25 \
        -c:a aac -b:a 128k -af apad -movflags +faststart "$tmp/out.mp4" 2>"$tmp/err"; then
    # wc -c 而不是 stat -c（GNU 专有，macOS 上会失败并打印误导性的 0B）
    size=$(wc -c < "$tmp/out.mp4" 2>/dev/null | tr -d ' ')
    say "烟测(中文图+字幕+静音 → MP4)" "OK (${size}B)"
  else
    say "烟测(中文图+字幕+静音 → MP4)" "失败：$(tail -2 "$tmp/err" | tr '\n' ' ')"; fail=1
  fi
  rm -rf "$tmp"
else
  say "烟测(中文图+字幕+静音 → MP4)" "跳过（上面的依赖没齐）"
fi

echo
if [ "$fail" -eq 0 ]; then
  echo "预检通过：讲解视频（对话窗口）依赖齐全"
else
  echo "预检未通过：请按上面的提示补依赖后重建镜像（deploy/Dockerfile 已含这些包）"
fi
exit "$fail"
