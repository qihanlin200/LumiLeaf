# Context50 · 端砚与 GPT 研究能力对照

本套件给两个系统相同的 18 篇 PDF、901 页分隔文本、题面与引用约定。沿用 [Context18 原始清单](../context18/cases/corpus.json)，单独维护 50 道新问题和 200 个核对点。正文依据仅来自该批资料。每题的 [参考解](references.tsv) 用来校验评分器，允许其他正确方案。

如需测 LumiLeaf 自身的完整研究流程，请看 [LumiLeaf 原生评测](../../../docs/research_agent/持续评测.md#6-lumileaf-原生研究与-context50)。可直接复用本页 prepare 生成的批次。

## 对已有的 LumiLeaf 与端砚报告做五维复评

在项目根目录用项目虚拟环境运行 `quality`。输入为带有端砚原始回执、论文和 LumiLeaf 原生批次的目录。默认从批次内的 `lumileaf` 读取原生答案。`--replace` 可重复使用，每项只替换对应题的 LumiLeaf 批次。原始报告和旧分数保持不变。

```sh
# 离线检查批次、原稿、论文和配对情况
.venv/bin/python -B -m scripts.research_eval.context50.quality build/context50-ll-du-ten --replace J1=build/context50-j1-support --out build/context50-quality-v2 --check
# 默认从已有的评审回执离线汇总
.venv/bin/python -B -m scripts.research_eval.context50.quality build/context50-ll-du-ten --replace J1=build/context50-j1-support --out build/context50-quality-v2
```

首次获取评审回执需要在第二条命令后显式添加 `--judge`，会使用当前配置的 deepseek-flash 模型额度。每题两次请求，每次同时评价两份报告，10 题共 20 次。默认并发 3，可用 `--workers` 调整为 1 到 4。保存启动记录和原始回执，对输入和回执校验哈希。已完成的请求直接复用，启动后缺失回执的请求不会自动重发。若换题、改稿或改提示词，请用新目录。回执不全或两轮模型配置不一致时不发布总分。

两轮交换匿名报告的位置。每轮使用同一题目、四个任务要点、双方引用页和题库参考页的文本并集。统一引用格式，允许等价实现。每个任务要点给 0 至 4 分，其余各维给 0 至 10 分，统一换算为百分制。任务完成度占 30%，事实准确性占 25%，引用与证据支持度占 20%，推理与逻辑一致性占 15%，可读性与可操作性占 10%。每题取两轮均分，各题等权。旧关键词与参考页覆盖分仅作诊断。

`index.html` 可离线切换指标、展开报告和查看两轮依据。保留原批次目录以便跳转到原稿和 PDF。`report.md`、`results.csv`、`claims.csv`、`report.json` 分别提供文字版、逐题分数、主张核查和完整汇总。未能定位核对页的支持或矛盾判断标为待核并保留原判。重点主张抽查无法替代逐句人工核验。换序有助于观察位置偏差，同模型两轮仍可能共享偏差。生成开销取自原运行记录，缓存命中率按输入 Token 加权，另列评审消耗。

复评单题时可用 `--ids H5` 并指定独立输出目录。只核对选中题目的两份交付，不会触发其他题目的评审。
例如 `.venv/bin/python -B -m scripts.research_eval.context50.quality build/context50-ll-du-ten --ids H5 --replace H5=build/context50-h5-ratio --out build/context50-h5-quality` 可离线汇总已取得的两轮回执。

## 评什么

| 组 | 目标 | 重点错误 |
|---|---|---|
| A | 短问与需求识别 | 直接空谈，未选中可用机制 |
| B | 机制还原与设计理由 | 只复述结果，缺少状态、操作或依赖 |
| C | 数值推演与预算 | 错分母、漏计执行、把适配时延当单次请求时延 |
| D | 跨论文辨析 | 混淆更新的对象、层次或时机 |
| E | 受限条件下的落地 | 忽略 API、存储或时延限制 |
| F | 故障定位与修复 | 从现象直接跳到结论 |
| G | 实验设计与因果判断 | 混杂因素、预算或反证条件缺失 |
| H | 反驳错误前提与证据边界 | 迎合错误断言、把样本外推为总体 |
| I | 固定历史下的追问 | 继续回答上轮目标，忽略本轮修正 |
| J | 综合决策与交付 | 缺少可测试的方案和停止条件 |

每组 5 题。难度 1、2、3 分别为 6、31、13 题。I 组给出同一段历史摘要，在新会话测试指代和约束变更。该组未测试跨会话持久记忆。A 组测最终回答是否切中短问，不能直接观察两个产品的内部路由。10 组按题等权，不把时长和 token 折入内容分。

## 操作

在仓库或独立工具包根目录运行。Python 3.9+，离线评分只需要标准库。材料准备另需 PyMuPDF。端砚需桌面端和已登录的 CLI，可用 DUANYAN_CLI 指定路径。GPT 侧需已登录的 codex 命令，使用支持 exec、--json、--ephemeral 和 --ignore-user-config 的版本。端砚沿用桌面模型，使用 codex harness。GPT 通过独立的只读 Codex 会话执行，模型可用 prepare --model 指定。两个后端都能自行选择材料，不提供标准页或检索答案。

```bash
python -B -m scripts.research_eval.context50 check
python -B -m unittest discover -s tests -p test_context50.py
python -B -m scripts.research_eval.context50 prepare build/ctx50 --pdfs "$PDFS"
python -B -m scripts.research_eval.context50 run build/ctx50 --live --workers 2
python -B -m scripts.research_eval.context50 score build/ctx50
```

PDFS 指向包含原始文件名的 18 份 PDF 的目录。check 导出题册和不含评分依据的 questions.jsonl。prepare 需使用新目录，校验哈希、页数和 40 个文本定位点。追加 --ids A1 C2 E1 可只准备三题。仅 run --live 使用模型额度。完整批次有 100 个独立任务，实际模型调用可能更多。默认两个进程，每次各跑一端，遇到失败该组结束后停下。双方工作区包含独立的只读资料副本，单批完整执行约需数 GB 临时空间。模型接收其读取的材料，题库和评审信息不进入工作区。目录隔离和提示限制不能替代操作系统级访问审计。

- 已经交付的结果重跑时跳过。端砚断线时只查询既有会话，遇到待审批需在端砚查看。用 run <目录> --live --resume-duanyan A1 等待原会话，再运行正常命令接续其余题。不会自动向不确定的会话重发。GPT 的不完整调用请保留原目录，另开批次重测。
- 对照结果在 reports/report.md、report.json、report.csv。每题存提示、答复、模型与用量回执。模型请求数缺失不能用命令数代替。输入包含缓存读取，两端计量定义可能不同。时长含会话启动，断线后单独恢复的时长留空。报告按每个指标双方均有读数的题配对，按组展示配对分母。缺交付不进入均值，命令返回非零。小样本、模型变化或严重缺失时不据此排总名次。
- 冻结题面、材料与规则。评分判据订正后可用 score <目录> --regrade 复评原回答，仍核验已提交题面及语料摘要。保留原规则与报告副本再复评，报告内记录评分器与规则版本。
- 线上真实试跑与 CI 分开。CI 仅执行离线检查和回归测试。不要提交工作区副本、模型输出和本地绝对路径。

## 两种读数

**自动覆盖**按每题 4 条判据分别检测，单条 20 分。同组表达须在规范化文本 190 字内出现，可使用同义表述。另有 20 分按命中要点附近 150 字内打到的参考页比例给分，格式如 [P13:5]。删除题面、引用号再匹配，单列越界页。文献号与页号对应原 PDF，候选页不穷尽所有正确出处。参考解和复述题面各 50 份供回归使用，不能据此估计真实评分误差。自动覆盖可筛查漏项，但可能误判否定、错配数字、同义方案、引文蕴含和正确替代页。

**匿名复核**按题随机排列，隐藏平台标记，原始文风仍可能暴露来源。仅把 reports/blind 及材料给评审，私有映射保留。复制 template.json 到独立路径填写，勿直接编辑自动生成的模板。按题册四个要点、原文支持度、结论与适用边界共 6 项各给 0 至 2 分，理由必填。0 为错误或缺失，1 为有部分依据但不完整，2 为完整、正确且可复核。替代来源和等效机制按实际贡献认可。总分按 12 分等比换算。运行 score <目录> --review <复核.json>，独立输出 reviewed.*。如判据变过同时使用 --regrade。不要将自动分与复核分直接相加。
