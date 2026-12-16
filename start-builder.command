#!/bin/bash
# 双击运行（macOS）：用 http://localhost 打开知识图谱构建器，Safari 下载即可正常工作。
# Double-click on macOS: serves builder/ on http://localhost so Safari downloads work.
# 第一次如被拦截：右键 → 打开。 关闭本窗口即停止。 Close this window to stop.
cd "$(dirname "$0")" || exit 1
[ -f builder/index.html ] && cd builder   # repo layout; otherwise index.html is next to this file
if [ ! -f index.html ]; then echo "找不到 index.html，请把本文件和 index.html 放在同一个文件夹。"; read -r; exit 1; fi
PORT=8765
URL="http://localhost:$PORT/index.html"
if ! command -v python3 >/dev/null 2>&1; then
  echo "需要 python3。macOS 会提示安装“命令行开发者工具”，安装后再双击本文件。"
  python3 --version
  read -r -p "按回车关闭 / Press Enter to close"; exit 1
fi
echo "构建器地址 / Builder: $URL"
echo "不要关闭本窗口 / Keep this window open while you work."
( sleep 1; open -a Safari "$URL" 2>/dev/null || open "$URL" ) &
exec python3 -m http.server "$PORT" --bind 127.0.0.1
