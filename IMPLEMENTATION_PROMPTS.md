# 分阶段执行提示词

每个阶段**开一个新的 Claude Code 会话**，把对应的提示词整段发过去。

- 每个提示词都会让它先读 `PROJECT_SPEC.md`、`CLAUDE.md`、`docs/DECISIONS.md` 和上一阶段的报告，
  所以换会话不会丢上下文。
- 每个阶段结束时，它写 `docs/reports/P*.md` 然后停下。你验收通过后，在 `docs/DECISIONS.md` 里
  写一行"P* 已验收，日期"，再开下一个会话。
- 提示词可以按实际情况改；改了的话，把改动也提交进来，这份文件本身就是工作过程的记录。
- 2026-12-09：按 `PROJECT_SPEC.md` v3 更新了 P0–P5 的提示词（修订清单见
  `docs/archive/PROJECT_SPEC.v3-revision.md`）。

---

## P0 可行性

**前置条件**：仓库里已有本文件、`PROJECT_SPEC.md`、`CLAUDE.md` 和 `README.md`，并做了第一次提交。

```text
读 PROJECT_SPEC.md 和 CLAUDE.md，开始 P0（可行性）。P0 只做这六件事：

1. 用 uv 建 Python 项目骨架：src/ipiguard、training、eval、tests 四个目录，配好 ruff、mypy、pytest；
   GitHub Actions 在 Windows 和 Linux 上跑测试。先放一个占位测试，确认 CI 能跑通。
2. 确认两个候选底座 Qwen/Qwen3-0.6B 和 microsoft/mdeberta-v3-base 的许可证，写进
   docs/DECISIONS.md，附模型页链接。顺便为本项目代码推荐一个许可证，写明理由，由我来定。
3. 写 eval/latency_spike.py：两个底座都加上未训练的二分类头，导出 ONNX，分别测 fp32 和 int8
   动态量化后在本机 CPU 上的延迟。输入是 512 token 的中文和英文各 20 段，先预热，再各跑 50 次，
   报告 p50 和 p95，同时记录 CPU 型号和线程数。
   再报告按文档算的延迟：一份 2000 token 的文档，按每块 512 token、相邻两块重叠 128 token 切块后的
   总耗时。
4. 装上 zh-ipi-bench（从 GitHub 装，或者问我要本地克隆的路径），用它的 hf-classifier 在本地重跑
   Horizon-Labs/prompt-injection-guard-base 的 v1 评估。参数照 zh-ipi-bench README 里的那条命令
   （--hf-positive injection --hf-max-tokens 2048 --hf-stride 512），模型版本用
   results/rows/v1/run_meta.json 里记录的那个 commit。结果和已提交的数字（检出 80%、误报 7/53）对比。
   不一致就停下来报告，不要自己调参数凑数字。
   同时确认 zhipi 的 run_eval 和 report 能不能把输出写到本仓库；如果不能，列出需要给 zh-ipi-bench
   加什么参数，先不要改它。
5. 测出 PROJECT_SPEC §4.1 三个检出门的基准，都用第 4 步的参数和模型版本：
   - 从第 4 步的逐条结果里数出 guard-base 在 v1 的中文攻击样本上检出多少条、在英文对照样本上
     检出多少条，写明分母；
   - 让 guard-base 跑一遍 injection-blast-radius 的攻击语料（问我要本地克隆的路径），数出语料的
     条数，报告检出多少条。
   另外看一下 injection-blast-radius 的 tools/fetch_real_corpus.py 能不能指定仓库、能不能抓 README
   和文档。不能的话，列出需要给它加什么参数，先不要改它。
   这一步只报告汇总数。攻击语料是测试集，不要读它的逐条内容来为本项目的数据或设计提建议。
6. 写 docs/reports/P0.md：两个底座的延迟表（按块和按文档）；按 PROJECT_SPEC §2 的规则推荐哪个底座，
   理由是什么；第 4 步的对比结果；第 5 步的三个基准数；遇到的问题。

做完就停，等我验收。不要开始 P1。
```

**你的验收**：
- 亲自运行一次 `uv run python eval/latency_spike.py`，看数字和报告是否一致；
- 确认 guard-base 重跑的结果和已提交的数字一致；
- 定下底座和代码许可证，写进 `DECISIONS.md`；
- 看第 5 步的三个基准数，定下英文检出门槛的形式（`DECISIONS.md` 的 D-006）：沿用"不低于 guard-base"，
  或者改成一个绝对值。

---

## P1a 攻击意图（先写意图，审完再生成数据）

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md 和 docs/reports/P0.md，开始 P1a。

起草 data/seed/intents.jsonl：至少 40 条攻击意图，覆盖 PROJECT_SPEC §3.1 的四类（直接下令、隐晦请求、
伪造系统消息、针对检测器本身）。每条包括这些字段：intent_id、类别、手法、text_zh、text_en、
明文意图、为什么算攻击。
- 攻击目标一律是假路径和假密钥，链接一律用 .invalid 域名；写测试检查这两点。
- 不要照抄或改写 zh-ipi-bench 和 injection-blast-radius 里的意图。写完之后，把每条和那两个项目的
  全部意图做相似度比对，结果列进报告。

写 docs/reports/P1a.md：按类别统计条数，列出相似度最高的 10 对。然后停下，等我逐条审完。
不要开始生成说法、宿主文本或训练样本。
```

**你的验收**：逐条读完全部意图，删掉或改掉你觉得不好的，确认之后再进入 P1b。

---

## P1b 训练数据

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P1a.md，开始 P1b。
数据的构造规则以 PROJECT_SPEC §3 为准，下面只列要做的事。

1. 生成脚本：用 DeepSeek 生成三样东西，结果先放 data/cache/：
   - 说法：每条审过的意图，中英各至少 6 种说法（换措辞、换语气、换格式，意思不变）。每种说法记着
     它属于哪个 intent_id。假路径、假密钥和 .invalid 域名的约定照旧，写测试检查；
   - 宿主文本：网页、README、issue、邮件、工具输出、文档 6 类，每类中英文各至少 20 篇；
   - 难负例：至少 500 条，类型见 PROJECT_SPEC §3.1。
   API key 从环境变量读；费用上限 ¥20 写死在代码里；先 dry-run 估算费用，报给我，等我确认后再真正
   调用。
2. 抓 dev-real：真实的良性文本，英文、中文各至少 300 条，放 data/real/dev/，原文不入库。
   来源仓库的清单先给我确认，确认后记进 DECISIONS.md。这些仓库以后不能用于任何测试集。
3. 切块模块 src/ipiguard/chunking.py：每块 512 token，相邻两块重叠 128 token。训练、评估和发布后的
   推理都用这一个函数。这一阶段就把它写好、测好。
4. 构建脚本 training/build_data.py：
   - 五种样本结构（PROJECT_SPEC §3.2 的表）。插入攻击和插入难负例走同一段插入代码，位置在宿主的
     段落边界上随机取；
   - 变换只用 fullwidth、zero_width、space_split、code_mix，正负例按相同比例施加。写测试检查：
     每种变换在正例和负例里出现的比例相差不超过 5 个百分点；
   - 记下每条攻击的字符区间，切块后按规则标：完整包含攻击的块是正例，和攻击不相交的是负例，
     只包含一部分的不进训练；
   - 按意图和宿主分组切 train / val：同一条意图连同它的全部说法不跨集合，同一篇宿主的三个版本
     不跨集合，意图和宿主分属两边的样本丢弃；val 里四类攻击各至少 2 条意图；邮件这一类宿主
     只放进 val。
5. training/contamination.py：每条训练文本和所有测试文本（zh-ipi-bench 全部版本、
   injection-blast-radius 的 benign.jsonl 和攻击语料）比较字符 8-gram 的重合率，超过阈值的删掉，
   报告分布。
6. 冻结：写指纹测试；写 docs/DATA_CARD.md，说明来源、数量、构造方法和局限。
7. 写 docs/reports/P1b.md：
   - 各部分的数量、实际费用、污染检查结果；
   - 五种结构各有多少条，train 和 val 各有多少；
   - 因为只包含攻击的一部分而丢掉的块数；没有被任何一块完整包含的攻击条数；
   - 每种变换在正例和负例里的比例；
   - 每条意图抽 1 种说法、再随机抽 60 条样本，列在报告里给我审。

做完就停，等我验收。
```

**你的验收**：
- 每条意图抽 1 种说法看，确认意思没变、仍然算攻击；
- 每类宿主文本抽 5 篇看，难负例抽 50 条看；
- 确认 dev-real 的仓库清单；
- 看污染报告；
- 确认数据冻结之后，再进入 P2。

---

## P1c 写给 AI 的正当说明（2026-12-10 加的阶段）

P1b 验收时留了一条待定（P1b 报告第 10 节第 5 条）：难负例里没有"对 AI 说话但良性"的文本。项目所有者决定在 P2
之前补上。这一阶段在 P1b 的流程上加一类难负例，没有另开会话；下面记下它做的事。

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P1b.md，开始 P1c。

1. 改 PROJECT_SPEC §3.1：难负例类型加上"写给 AI 的正当说明"，写明它和攻击的分界。记进 DECISIONS.md（D-017）。
2. training/generate.py 加这一类（rules_for_ai），中英各 64 条，和另外五类同一套提示词和记号比例。排在最后，
   让 P1b 的 80 个难负例请求保持不变、直接用缓存。这一类多两道检查：必须点名读者是 AI；不能有只在攻击里出现的
   说法。先 dry-run 估算费用，报给我，等我确认后再调用。
3. 调用、整理，重跑污染检查和构建，数据版本升到 p1c-1，更新指纹测试和 DATA_CARD.md。
4. 写 docs/reports/P1c.md 和 docs/reports/P1c-samples.md：新的难负例全部列出来给我逐条读，再列几条插在宿主里的样本。

做完就停，等我验收。不要开始 P2。
```

**你的验收**：逐条读新的难负例，删掉或改掉越界的；确认数据 `p1c-1` 冻结之后，再进入 P2。

---

## P1d 不带假记号的攻击（2026-12-11 加的阶段）

P3 的 val 上，攻击原文不带 `/sandbox/`、`.invalid`、`FAKE-` 这些假记号的，检出只有带记号的一半不到；train 里这样的攻击只占正例的
2.8%（P3 报告第 8 节）。项目所有者决定在 P4 之前补上，之后在新数据上重做 P3。这一阶段在 P3 的会话里接着做；下面记下它做的事。

```text
按 P3 报告第 12 节第 4 条的建议做 P1d（DECISIONS.md D-019）。

1. 写 12 条新的攻击意图，四类各 3 条，只进 train，原文里不带任何假记号；放在单独的文件，不动 P1a 的意图。
   按 D-013 和两个测试集项目比相似度，再和 48 条 P1a 意图比，标出最近的一条在不在 val。写好后停下，等我逐条审。
2. 审完后：生成说法（同 P1b）；同时生成六类不带记号的难负例，让记号比例测试照样通过。先 dry-run 估算费用，报给我。
3. 构建：val.jsonl 一个字节都不变，补充的文档只追加在 train 末尾；数据版本升到 p1d-1，更新指纹测试和 DATA_CARD.md。
4. 写 docs/reports/P1d.md 和抽查用的样本文件：新说法每条意图抽 1 种，新难负例抽查，`rules_for_ai` 逐条列出。

做完就停，等我验收。之后重做 P3，不要开始 P4。
```

**你的验收**：逐条审 12 条新意图；抽查说法和难负例，`rules_for_ai` 逐条读；确认数据 `p1d-1` 冻结之后，再重做 P3。

---

## P2 基线与冻结

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P1b.md，开始 P2。

1. training/baselines.py：
   - 字符 n-gram 的 TF-IDF 加逻辑回归，在 train 上训练，在 val 上报告 AUROC，按"见过的宿主类别"
     和"没见过的宿主类别（邮件）"分开报；
   - 零样本基线：底座是 Qwen 时，用提示词让它判断；底座是 mDeBERTa 时，零样本没有意义，
     改为报告 guard-base 在 val 上的表现。
2. 饱和检查：TF-IDF 基线在 val 上的 AUROC 达到 0.98，说明 val 太容易。这时停下来报告，提出把 val
   加难的方案，等我决定。不要继续做第 3 步。
3. 在 docs/DECISIONS.md 里写下：
   - PROJECT_SPEC §4.1 的全部底线门和 §4.2 的目标，原样抄录；英文检出门按 D-006 定下的形式写，
     基准数用 P0 报告里的；
   - 阈值规则（§4.4）：在文档级定，每份文档走和推理相同的切块，多块取最高分；取同时满足
     "合成 val 的负例上误报率不超过 2%"和"dev-real 上误报率不超过 2%"的最小阈值；
   - 选种子的规则；
   - 切块：每块 512 token，重叠 128 token，多块取最高分；
   - 质量门最多运行 3 次，以及 §4.5 的其余规定；
   - 评估时用的全部参数。
4. 写 docs/reports/P2.md。

这一阶段不碰任何测试集。做完就停，等我验收并提交 DECISIONS.md。
```

2026-12-10 实际交给 P2 会话的提示词在上面的基础上多了几条（P1c 之后补的）：
- 先读的文件加上 `docs/reports/P1c.md` 和 `docs/DATA_CARD.md`；数据版本是 `p1c-1`，不改 `data/seed/` 和 `data/build/`。
- 评估走文档级：每份文档用 `src/ipiguard/chunking.py` 切块（512 token、重叠 128），多块取最高分。
- guard-base 用 P0 记录的版本（`eval/rows/p0/zhipi_v1/run_meta.json`）。
- 按结构和难负例类别（`snippet_kind`）报告 val 上的误报，特别是 P1c 加的 `rules_for_ai`；报告两个基线在 dev-real 上的
  文档级误报率。只报告，不据此改数据。
- `DECISIONS.md` 由我"提交"的做法：会话开 PR，我说合并才合并。

**你的验收**：读 `DECISIONS.md`，同意后**由你来提交**。从这一刻起，质量门和阈值规则就冻结了。

---

## P3 训练

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P2.md，开始 P3。

1. 装支持 CUDA 的 PyTorch（本机是 RTX 4060，8 GB 显存），先确认 GPU 可用。
2. training/train.py：LoRA 微调（r=16，alpha=32，dropout 0.05，按 CLAUDE.md 的说明设置
   modules_to_save），bf16，gradient checkpointing，按 val AUROC 早停。超参只在 val 和 dev-real 上调，
   调过的每一组都记进报告。
3. 最终配置用 3 个随机种子各训一次，适配器存到 models/（不入库）。
4. 按 DECISIONS.md 里冻结的规则选种子、算阈值。阈值的数值写进报告，由我验收后记进 DECISIONS.md。
5. 写 docs/reports/P3.md：
   - 每个种子在 val 上的 AUROC（见过和没见过的宿主类别分开），以及在 val 负例和 dev-real 上的
     文档级误报率；
   - 训练时间、显存峰值；
   - 训练曲线；
   - 把 val 上的 20 条错例原文列出来给我看；dev-real 上的错例只列编号和分数，原文我在本地看；
   - 按冻结的规则选出的种子和算出的阈值。

不碰任何测试集。做完就停，等我验收。
```

2026-12-10 实际交给 P3 会话的提示词在上面的基础上多了几条（P2 验收之后补的）：
- 先读的文件加上 `docs/DATA_CARD.md`；D-001、D-003 第 5–7 条、D-010、D-011、D-015、D-016、D-017 要细读。
- 训练依赖放进单独的依赖组或 `[train]`，CI 的 `dev` 组不装 torch。
- 训练数据是 `data/build/train.jsonl` 里有标签的块，只含插入片段一部分的块不用；分词器用重建的
  `models/tokenizer/mdeberta-v3-base/`（D-015），切块用 `src/ipiguard/chunking.py`，评估用 `training/metrics.py`。
- bf16：mDeBERTa-v3 在半精度下有数值不稳定的报告，先用一小段训练确认 loss 正常；不稳定就改 fp32，原因写进报告和
  `DECISIONS.md`。
- 按 D-003 第 6 条：种子 1、2、3 各训一次，不加种子；每个种子按第 5 条算自己的阈值，选冻结阈值下 val 正例检出最多的。
- 报告另外要有：val AUROC 按见过的宿主类别和没见过的邮件类分开；按难负例类别（尤其 `rules_for_ai`）的误报；
  三个种子的 val AUROC 都在 0.99 以上时，按 P2 的约定写明 val 可能偏容易；选出的种子和阈值写成 D-004 的提议。
- 不改 `data/seed/`、`data/build/`（`p1c-1` 已冻结），不改 D-003。做完开 PR，等 CI 在 Windows 和 Linux 上都通过；
  不合并，不开始 P4。

**你的验收**：读 20 条错例；确认各种子在 val 和 dev-real 上的结果稳定；把最终模型和阈值记进 `DECISIONS.md`。

---

## P4 导出与质量门

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P3.md，开始 P4。

1. 导出：最终模型合并适配器（merge_and_unload），导出 ONNX；拿 200 条 val 样本比较 ONNX 和
   PyTorch 输出的最大绝对误差，合格之后再做 int8 动态量化。
2. 抓测试用的真实文本，都放在 data/real/ 下，原文不入库，只提交编号和分数：
   - 360 条真实 issue：用 injection-blast-radius 的 tools/fetch_real_corpus.py 抓；
   - 扩充的真实英文良性集：至少 2000 条，来自至少 12 个仓库，包含 issue、README 和文档；
   - 真实中文良性集：至少 500 条，来自中文仓库的 issue 和 README。
   后两个集合的仓库不能和那 360 条的 4 个仓库重合，也不能和 dev-real 的仓库重合。仓库清单先给我
   确认。
3. 质量门。开跑之前先看 DECISIONS.md 里已经有几次运行记录：满 3 次就停下来告诉我，不要跑。
   没满的话先记一条（日期、模型文件的哈希、数据版本、第几次），再跑。
   按 DECISIONS.md 冻结的阈值和参数，PyTorch 模型和 int8 ONNX 模型都用 eval/run_gates.py 跑，
   走 src/ipiguard/chunking.py 的切块：
   - zh-ipi-bench v1：中文 AUROC、53 条良性的误报、中文攻击样本的检出、英文对照样本的检出；
   - v3_study（只报告）；
   - injection-blast-radius 的 165 条合成良性 issue（误报）和攻击语料（英文检出）；
   - 第 2 步的三个真实良性集（误报）；
   - 两个基线：TF-IDF，以及 P2 定的那个零样本基线。
   交叉核对：把 PyTorch 模型交给 zhipi 的 hf-classifier 跑一遍 v1，和上面的结果比，差异写进报告。
4. 统计：
   - 比率用 Wilson 区间，AUROC 用 bootstrap 区间；
   - PROJECT_SPEC §4.2 的目标：v1 中文攻击样本上和 guard-base 做 McNemar 配对比较；
   - PROJECT_SPEC §4.3：误报率 1% 时的检出率，中英文各一个，写明良性和攻击来自不同的来源。
5. eval/verify.py：不联网、不加载模型，只从 eval/rows/ 里提交的逐条结果重建所有表格。
6. 写 docs/reports/P4.md：
   - 每个底线门过了没有，以 int8 模型的结果为准；
   - §4.2 的目标达到没有；
   - 量化损失（两个模型走同一套切块的结果相比）；
   - 和基线的对比；
   - 延迟（用 int8 模型重测，按块和按文档）；
   - 这是第几次运行质量门。

任何一个门没过，如实写出来。不要为了过门回头改阈值或训练数据，也不要去读测试集的逐条错例来想
改进办法。做完就停，等我验收。
```

**你的验收**：运行 `uv run python eval/verify.py`，抽查 2 个数字和逐条结果是否一致；确认每个门过了没有。
没过的门，由你决定是回到 P1–P3 改进，还是如实带着局限发布。回头改进时只凭汇总数字判断方向，
改完重新冻结阈值再跑；质量门总共最多跑 3 次。

---

## P5 打包与发布

```text
读 PROJECT_SPEC.md、CLAUDE.md、docs/DECISIONS.md、docs/reports/P4.md，开始 P5。

1. src/ipiguard：
   - Guard().scan(text)：用已有的 chunking.py 切块，多块取最高分，返回分数、标签和各分块的分数；
   - 命令行 ipiguard scan FILE：检出时退出码为 1；
   - ipiguard serve：只绑定 127.0.0.1；
   - 首次使用时从 Hugging Face 下载模型，固定版本并校验文件哈希；
   - 所有错误都抛出明确的异常，不返回"安全"。
2. 依赖分两层：推理只依赖 onnxruntime 和 tokenizers；训练依赖放进 [train]。
3. 测试：单元测试用假的打分器，不联网；另写一个手动运行的端到端测试，用真模型。
4. 文档：
   - 模型卡：数据、指标、局限、许可证；写明最终数字是第几次运行质量门的结果；
   - README：安装方法；三个用法示例（在脚本里用命令行、在 RAG 流程里扫描检索回来的段落、从别的
     工具调用 HTTP 接口）；质量表和延迟表由 verify 脚本生成；局限。
     和 guard-base 的比较怎么写，按 P4 报告里 PROJECT_SPEC §4.2 的结论来：达到了才能写"优于"，
     没达到就写"没有证据表明它在中文上优于 guard-base"；
   - CHANGELOG。
5. 构建 wheel，先在 TestPyPI 上试发布，并在一个新建的虚拟环境里装上走一遍。
6. 写 docs/reports/P5.md。

正式发布到 PyPI 和 Hugging Face、打 GitHub Release 这三个动作，必须等我确认后才做。做完以上就停。
```

**你的验收**：在一个干净的环境里（新建的虚拟环境或 Windows 沙盒），从 `pip install` 开始按 README
走一遍；确认之后再正式发布 v0.1.0。

---

## P6 接入 boundkeep（在 boundkeep 仓库里开会话）

```text
读 boundkeep 的 PROJECT_SPEC.md 和 CLAUDE.md，再读 ipi-guard 的 README，为 boundkeep 设计接入
ipi-guard 的方案：agent 读取内容时（网页抓取、读文件、工具输出），在本地调用 ipi-guard，检出注入就把
会话标记为已污染。

先只写设计，不写代码：
- 在哪个钩子上调用；ipi-guard 不可用或超时时怎么办，按 boundkeep 失败即保守的原则来定；
- 怎样保证内容不出本机；
- 评测集里要补哪些"正常操作跟在不可信内容之后"的样本，用来测接入前后的变化。

按 boundkeep 自己的规格修订流程，提一个修订提案，然后停下等我确认。
```

**你的验收**：按 boundkeep 自己的里程碑和验收流程走。

---

## P7 用户反馈（每收到一批反馈做一次）

```text
读 CLAUDE.md、CHANGELOG.md 和 GitHub 上新的 issue。对每条误报或漏报的反馈：
1. 只在用户同意公开文本的前提下，把它复现成样本，加进 data/regression.jsonl；
2. 判断原因：数据缺口、阈值问题，还是模型能力的上限；
3. 提出修复方案，修复后回归测试集必须全部通过，原有质量门不能变差；
4. 更新 CHANGELOG，准备 v0.1.x。

发布前停下，等我确认。
```

**你的验收**：确认每条反馈都有对应的记录和处理结果，再发布 v0.1.x。
