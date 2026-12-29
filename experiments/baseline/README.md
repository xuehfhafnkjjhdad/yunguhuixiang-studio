# experiments/baseline — 回归基线

固定回归样例与验收基线存档（ADR F1~F4 / 改造清单第 7 条）。

| 文件 | 作用 |
|---|---|
| `regression_script.json` | 固定 10 句标准台本：2 角色（阿澈/小谷）、默认语速、默认情绪，不随选题更换 |
| `baseline.json` | 当前验收基线：引擎/音色/参数快照 + 参考时长 + 指标摘要 + 待填的人工盲听评分 |
| `baseline_prev.json` | 上一次基线的备份（`--set-baseline` 更新时生成） |

跑回归：

```bat
cd /d D:\ai-tts\indextts2-studio
.venv\Scripts\python.exe -m pipeline.run --regression --label v1_indextts2_mp3
.venv\Scripts\python.exe -m pipeline.run --regression --label v2_xxx --set-baseline
```

成片与报告写到 `D:\ai-tts\输出成品\experiments\baseline\<批次>\`，说明见 `docs/qa_objective.md`。
