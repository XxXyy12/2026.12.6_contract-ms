#!/usr/bin/env bash
# 创建项目根目录虚拟环境 .venv 并按国内镜像安装依赖
# Windows 请使用 PowerShell 等价命令（见 README）：
#   python3.11 -m venv .venv
#   .venv\Scripts\Activate.ps1
#   pip config set global.index-url https://pypi.tuna.tsinghua.edu.cn/simple
set -e

cd "$(dirname "$0")/.."

python3.11 -m venv .venv
source .venv/bin/activate

# 国内镜像：清华源
pip config set global.index-url "https://pypi.tuna.tsinghua.edu.cn/simple"
pip config set global.trusted-host pypi.tuna.tsinghua.edu.cn
pip install --upgrade pip
pip install -r requirements.txt

echo "[setup_env] done. activate with: source .venv/bin/activate"
