---
name: github-sync
version: 1.0.0
description: 一键同步云谷回响项目到 GitHub（自动拉取最新 + 自动上传最新）。封装了仓库地址、推送流程、以及本机实测过的网络坑与解法（GitHub 直连不稳定→API/gh-proxy 回退、浅克隆导致 index-pack failed→orphan 干净提交、GCM 非交互认证、gh-proxy 不支持认证 push）。每次要更新代码时直接调用本 skill 即可，无需重复回忆推送步骤。触发词：上传github、推到github、同步仓库、拉取最新、push、pull、更新仓库、发布版本、github同步。
---

# GitHub 同步技能（云谷回响）

**一句话**：`python skills/github-sync/scripts/sync.py push "提交说明"` 自动提交并推送最新代码；
`python skills/github-sync/scripts/sync.py pull` 自动拉取队友最新改动。

## 仓库信息（已固化，无需每次输入）

- 仓库：`https://github.com/xuehfhafnkjjhdad/yunguhuixiang-studio.git`
- 默认分支：`main`
- 队友分支示例：`competition/pixel-ui`
- 代理前缀（拉取用）：`https://gh-proxy.com/` + 仓库地址

## 用法

```bash
# 查看本地与远端差异
python skills/github-sync/scripts/sync.py status

# 拉取队友最新（自动优先 gh-proxy 代理，失败回退直连）
python skills/github-sync/scripts/sync.py pull

# 拉取指定分支到本地同名跟踪分支
python skills/github-sync/scripts/sync.py pull competition/pixel-ui

# 提交并推送最新（自动 add -A + commit + push，直连失败自动重试）
python skills/github-sync/scripts/sync.py push "feat: 你的改动说明"
```

## 本机实测的坑与自动处理

| 坑 | 脚本自动处理 |
|---|---|
| GitHub 直连 443 不稳定（Connection reset / 超时） | **拉取**自动走 gh-proxy 代理（公开仓库读取无需认证）；**推送**直连重试 3 次 |
| gh-proxy 不支持「认证 push」 | 推送只走直连；拉取才用代理 |
| 仓库是浅克隆 → push 报 `did not receive expected object` / `index-pack failed` | 提示改用 `upload-main` 干净历史分支（root commit，无缺失对象） |
| GCM 弹窗卡死（无 tty） | 自动设置 `GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=Never` |
| 队友改动只在其他分支 | `pull <branch>` 拉到本地同名分支，再 `git diff` 审阅后合并 |

## 上传前安全检查（脚本自动执行）

- 提交前扫描明文密钥（`sk-*`、`api_key=`、ASR 密码），命中则**中止**并提示。
- `pipeline/config.json`（含密钥）已被 .gitignore 排除。

## 标准工作流（每次更新）

1. `sync.py pull`  → 先拉队友最新，避免冲突
2. 本地开发/改动
3. `sync.py status` → 确认改动清单（人工过一眼）
4. `sync.py push "说明"` → 自动提交推送

## 注意

- 推送分支：脚本默认推 `upload-main:main`（干净历史）；如在其他分支开发，用 `PUSH_REF` 环境变量覆盖。
- 密钥/模型/产物不入库：`.gitignore` 已排除 `pipeline/config.json`、`bin/`、`vendor2/`、`longform/`、`*.wav` 等。