#!/usr/bin/env bash
# 真实模型启动：临时环境变量映射（README 第 2 节「真实模型」的一键版）。
# 密钥不写入代码或仓库：这里只引用系统环境变量名 DEEPSEEK_API_KEY，
# 由 shell 展开后传给 AGENT_API_KEY，脚本本身不读取、不打印、不落盘密钥值。
# .env 文件不会被本项目自动加载，因此不需要也不应该把密钥填进 .env。
#
# 用法（Git Bash / bash）：
#   bash run.sh                        进入交互式 REPL（/switch、/todos、/quit）
#   bash run.sh "算一下 12 乘 7"        单次提问
#   bash run.sh --trace "1 除以 0"     透传任意 CLI 参数
set -euo pipefail
cd "$(dirname "$0")"
: "${DEEPSEEK_API_KEY:?系统环境变量 DEEPSEEK_API_KEY 未设置，请先在 Windows 用户/系统环境变量中配置}"
exec env \
  AGENT_API_BASE=https://api.deepseek.com \
  AGENT_API_KEY="$DEEPSEEK_API_KEY" \
  AGENT_MODEL=deepseek-flash \
  AGENT_TIMEOUT=60 \
  python cli.py "$@"
