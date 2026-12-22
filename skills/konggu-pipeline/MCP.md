# 云谷回响 · MCP 接入指南

把云谷回响封装成 **MCP Server**，让智能体办公软件（Claude Code / Codex / Cursor / Cherry Studio 等支持 MCP 的客户端）直接调用本软件能力：

> **选题搜索 → 选选题 → 生成框架 → 写台本 → 交给软件出音频播客**

## 启动方式

MCP Server 由客户端以**命令方式**启动（stdio 传输），无需手动常驻：

```bash
D:\ai-tts\indextts2-studio\.venv\Scripts\python.exe -m pipeline.mcp_server
```

## 客户端配置（mcpServers）

在智能体软件的 MCP 配置文件里加入：

```json
{
  "mcpServers": {
    "konggu-pipeline": {
      "command": "D:\\ai-tts\\indextts2-studio\\.venv\\Scripts\\python.exe",
      "args": ["-m", "pipeline.mcp_server"],
      "cwd": "D:\\ai-tts\\indextts2-studio"
    }
  }
}
```

> 各客户端配置位置：Claude Code → `.mcp.json` / `claude mcp add`；Cursor → Settings→MCP；Codex → `~/.codex/config.toml` 的 `[mcp_servers]`。

## 可用工具（7 个）

| 工具 | 作用 | 关键参数 |
|---|---|---|
| `engine_status` | 查引擎状态（模型通道/工作目录/搜索源/TTS 在线） | — |
| `search_topics` | 围绕方向搜索/生成候选选题 | `direction`, `count`, `minutes`, `use_web_search` |
| `make_outline` | 为选题生成播客框架大纲 | `topic_title`, `minutes`, `style`, `angle` |
| `write_script` | 生成「名字：台词」分角色台本 | `topic_title`, `minutes`, `style`, `feedback` |
| `synthesize_podcast` | 台本交给软件渲染成音频（后台任务） | `script_text`, `fmt`, `verify` |
| `get_synthesis_task` | 查渲染进度/成片路径/质检 | `task_id` |
| `list_artifacts` | 列工作目录最近产物 | `limit` |

## 典型工作流（智能体编排）

```
1. search_topics("大睡理论", count=5, minutes=5)   → 拿候选
2. （人/智能体挑一个选题）
3. make_outline("AI负责卷人负责睡", minutes=5, style="轻松幽默")  → 框架
4. write_script("...", minutes=5, style="轻松幽默") → 台本
5. synthesize_podcast(script_text)                → task_id
6. get_synthesis_task(task_id) 轮询 → 拿到 mp3 路径 + 质检结果
7. list_artifacts() 查看落盘成品
```

## 前置条件

| 能力 | 要求 |
|---|---|
| 选题/写稿 | 本地模型（默认，零 API 费）或云端通道（设置里配 API Key） |
| 联网选题资料 | 设置里配置搜索源（博查/Bing）后 `use_web_search=true` 生效 |
| 出音频 | TTS 服务在线（`start_server.bat`，端口 7860） |
| 质检 | ASR 服务在线（端口 7861，可选） |

## 说明

- 渲染是后台任务：`synthesize_podcast` 立即返回 `task_id`，用 `get_synthesis_task` 轮询（避免工具调用超时）。
- 所有产物落到工作目录（默认 `D:\ai-tts\输出成品\<日期_标题>\`）。
- 密钥/模型/产物不入代码库（.gitignore 已排除）。