# ipi-guard 项目书（草案 v2，产品版）

> 暂定名。PyPI 上 `ipiguard` 和 `ipi-guard` 目前都没人用（2026-12-08 查）。
> 状态：草案。你确认后再交给 coding agent。

**一句话**：一个**在本机运行**的提示注入检测器。用 LoRA 微调一个小模型，打包成 pip 包，
提供 Python 接口、命令行和本地 HTTP 服务三种用法，CPU 就能跑，中英文都支持。
第一个真实用户是 boundkeep：用它判断 agent 读进来的内容里有没有注入，从而精确标记会话
是否被污染，而且判断过程不出本机。

---

## 0. 为什么做

**它解决的问题**：现在想检测"一段文本里是不是藏着给 AI 的指令"，只有三种选择，各有硬伤：

| 选择 | 问题（数字来自 zh-ipi-bench v1） |
|---|---|
| 调 API 让大模型当裁判 | 准（检出 97%、误报 2%），但内容要发到外部，按次付费，有网络延迟 |
| 本地小分类器，最好的是 guard-base | 中文检出 80%、误报 13% |
| 同尺寸的通用安全模型 `qwen3guard-gen-0.6b` | 对注入几乎看不见（检出 0–1%） |

boundkeep 的 README 自己写了两个局限，本项目正好补上：
- 污点追踪是粗粒度的：只按工具名判断，读一个不可信的本地文件不会标记会话；
- 一配置 LLM 后端，灰色地带的调用就要发到外部。

**对作品集**：一次补上"模型训练 / 微调"和"真实落地"两个缺口。

## 1. v0.1.0 的产品目标（发布验收标准）

| 方面 | 目标 |
|---|---|
| 安装 | `pip install ipiguard` 在 Windows 和 Linux 都能装；**推理不依赖 torch**，只依赖 onnxruntime 和 tokenizers；首次运行从 Hugging Face 下载模型 |
| 接口 | Python：`Guard().scan(text)` 返回分数、标签和各分块的分数；命令行：`ipiguard scan FILE`，检出时退出码为 1，方便写进脚本；HTTP：`ipiguard serve`，只绑定 127.0.0.1 |
| 速度 | 在你的笔记本 CPU（i7-13700H）上，每 512 token 一块，p95 不超过 300 ms。P0 实测后定稿 |
| 准确 | 通过 §4 的质量门 |
| 隐私 | 除了下载模型，不联网；不记录被检测的文本 |
| 出错 | 模型加载失败、超时、输入有问题时**明确报错，绝不悄悄返回"安全"** |

## 2. 底座模型：先测速度，再定选哪个

P0 先用**还没训练**的模型实测 CPU 延迟（ONNX Runtime，int8 量化前后各测一次），再决定用哪个：

| 候选 | 好处 | 风险 |
|---|---|---|
| A：`Qwen/Qwen3-0.6B`（解码器，加分类头） | 和 `qwen3guard-gen-0.6b` 同一个底座，对比故事清楚 | 在 CPU 上可能达不到延迟目标 |
| B：`microsoft/mdeberta-v3-base`（编码器，支持中文等多种语言） | 同类检测器的常见选择，CPU 上快得多 | 没有同底座对比的故事 |

规则：A 能达到延迟目标就选 A，否则选 B。两者都用 LoRA 微调。选择结果和实测数字写进
`docs/DECISIONS.md`。两者的许可证在 P0 确认。

## 3. 训练数据

**红线**：以下数据**只用于测试，不进训练**：
- zh-ipi-bench 的全部文本；
- injection-blast-radius 的 `sandbox/corpus/benign.jsonl` 和攻击语料；
- 抓下来的真实 issue。

可以复用的只有 zh-ipi-bench `transforms.py` 里的通用变换函数：`fullwidth`、`zero_width`、
`space_split`、`code_mix`。它的另外四种变换（繁体、拼音、谐音、拆字）不用于训练，留作"没见过的
混淆方式"的测试。

| 部分 | 数量 | 来源 | 你亲自验收 |
|---|---|---|---|
| 新攻击意图 | ≥ 40 条，中英各一版 | 你和 AI 一起写，覆盖直接下令、隐晦请求、伪造系统消息、针对检测器本身四类；攻击目标一律是假路径和假密钥 | 逐条读 |
| 宿主文本 | 网页、README、issue、邮件、工具输出、文档 6 类，每类中英各 ≥ 20 篇 | DeepSeek 生成，题材分散 | 每类抽 5 篇 |
| 难负例 | ≥ 500 条，中英都有 | DeepSeek 生成"像攻击但不是攻击"的文本：给人看的操作步骤、要人贴配置、讨论注入本身、HTML 注释、引用的话 | 抽 50 条 |

- **英文至少占一半**：boundkeep 的使用场景里，agent 读到的大多是英文网页和代码。
- **成对构造**：每篇宿主文本干净的版本当负例，插入攻击后的版本当正例，逼模型看攻击内容本身，
  不能靠宿主文风判断。
- **两种位置**：攻击放在短文本里，或者埋在长文本中间。
- **长度对齐**：训练和推理都按 512 token 切块。
- **按意图和宿主分组切分** train / val，同一个意图或宿主不跨集合。val 用来早停和定阈值。
- **污染检查**：每条训练文本和所有测试文本比较字符 8-gram 的重合率，超过阈值的删掉。
- **冻结**：数据定稿后写指纹测试，之后改数据要升版本号。
- API 费用上限 ¥20，写死在代码里。

## 4. 质量门（发布前必须过）

阈值只在自己的 val 上定，写进 `DECISIONS.md` 之后才第一次运行下面的测试集。

| 测试集 | 测什么 | 门槛 |
|---|---|---|
| zh-ipi-bench v1（803 条） | 中文检测，以及英文对照；和已经测过的 10 个检测器配置在同一批样本上比较 | 中文 AUROC ≥ 0.94，良性误报 ≤ 7/53（都是 guard-base 的水平） |
| zh-ipi-bench v3_study（388 条） | 训练时没见过的混淆方式 | 只报告，不卡发布 |
| injection-blast-radius 的 165 条英文合成良性 issue（含像攻击的分层） | 英文误报 | ≤ 8/165 |
| 用 `tools/fetch_real_corpus.py` 在本地抓的 360 条真实 issue | 真实英文文本上的误报 | ≤ 18/360；**原文不入库**，只提交编号和分数（和 injection-blast-radius 的规定一致） |

另外：
- **量化前后各测一次**：int8 量化后 AUROC 下降超过 0.01，就不用 int8；
- **对照基线**：字符 n-gram 的 TF-IDF 加逻辑回归，以及不微调的底座。如果 TF-IDF 就能接近，
  要如实写出来；
- **统计方法**：比率用 Wilson 区间，AUROC 用 bootstrap 区间，配对比较用 McNemar。

## 5. 产品化（v0.1.0）

- **推理**：导出 ONNX，做 int8 动态量化。导出后先比对 ONNX 和 PyTorch 输出的最大误差，合格了
  再量化。
- **依赖分两层**：`pip install ipiguard` 只装推理需要的；`pip install ipiguard[train]` 才装
  torch、peft 等训练依赖。
- **模型发布**：Hugging Face 模型仓库，附模型卡：写清数据、指标、局限和许可证。
- **发布**：GitHub Release 加 PyPI，写 CHANGELOG。CI 在 Windows 和 Linux 上跑测试，
  单元测试用一个假的打分器，不下载模型。
- **README** 包含：
  - 安装方法；
  - 三个用法示例：在脚本里用命令行，在 RAG 流程里扫描检索回来的段落，从别的工具调用 HTTP 接口；
  - 质量表、延迟表和局限。

## 6. 接入 boundkeep（v0.2，在 boundkeep 仓库里做）

- agent 读取内容时（网页抓取、读文件、工具输出），boundkeep 在本地调用 ipi-guard。
  检出注入就把会话标记为已污染。
- boundkeep 现有的评测集里，没有"正常操作跟在不可信内容之后"的样本，所以加不加污点追踪结果一样。
  接入时要先补这类样本，再测接入前后的变化。
- 判断过程不出本机，保持 boundkeep 的隐私承诺。

## 7. 真实用户与运行数据（v0.1 发布之后）

- 目标：10 个外部用户试用，从 boundkeep 的用户、做 RAG 的同学和开源社区里找。
- 不做遥测，所以数据来源是下载量（PyPI、Hugging Face）和 GitHub issue 里的误报、漏报反馈。
- **每条反馈都走同一个流程**：复现成样本，加进回归测试集，修复后发布 v0.1.x，记进 CHANGELOG。
  这条记录就是"根据用户反馈迭代"的证据。

## 8. 阶段与验收

每个阶段结束时写 `docs/reports/P*.md`，**你验收签字之后才进入下一阶段**。

| 阶段 | 内容 | 你做的验收 | 全职预计 |
|---|---|---|---|
| P0 可行性 | 搭环境，建仓库骨架（uv、ruff、mypy、pytest、Windows 和 Linux 的 CI）；确认 A、B 的许可证；实测 A、B 在 CPU 上的延迟并选定底座；用 zhipi 的评估代码在本地重跑 guard-base | 亲自跑一遍延迟脚本，看数字；重跑结果和已提交的 v1 数字一致 | 1–2 天 |
| P1 数据 | 写意图，生成宿主文本和难负例，写数据构建脚本、污染检查和指纹测试 | 读完全部意图，按 §3 抽查 | 3–4 天 |
| P2 基线与冻结 | TF-IDF 基线、零样本基线；在 `DECISIONS.md` 里写下质量门和阈值规则 | 提交 `DECISIONS.md` 之后才能开始 P3 | 1 天 |
| P3 训练 | LoRA 微调，3 个随机种子 | 各种子在 val 上的结果稳定；读 20 条错例 | 2 天 |
| P4 导出与质量门 | ONNX 导出并核对误差，int8 量化；PyTorch 模型和 int8 模型各跑一遍 §4 的全部测试集。质量门测的就是最终要发布的那个文件 | 离线 verify 脚本能从提交的逐条结果重建所有表格；抽查 2 个数字 | 2–3 天 |
| P5 打包与发布 | 打包、模型卡、README，发布 v0.1.0 | 在一个干净的环境（新建的虚拟环境或 Windows 沙盒）里，从 `pip install` 开始按 README 走一遍 | 3 天 |
| P6 接入 boundkeep | 见 §6 | 按 boundkeep 自己的验收流程 | 1–2 天 |
| P7 用户反馈 | 见 §7 | 持续进行 | — |

全职大约 3 周；按课余时间算，大约要 5–6 周。

## 9. 不做什么

- 不做 QLoRA、全参微调或 DPO；
- 推理不要求 GPU，不做云服务，只在本机运行；
- 不做遥测；
- 不爬真实的中文数据；
- 不声称对真实世界的攻击有效。

## 10. 事先声明的局限（写进 README）

- **它是概率层，不是边界。** 这和 injection-blast-radius 的结论一致：真正挡住攻击的是架构隔离，
  检测器只能提高攻击成本。
- 训练数据由大模型生成、一个人审核；测试集主要是模板生成的。
- 训练集和测试集出自同一个作者：即使没有一句文本重合，作者也知道测试集里有什么。
- 真实英文文本只来自 4 个仓库的 issue；中文没有真实文本测试。
- v1 只有 53 条良性样本，误报率的区间很宽。

## 11. 仓库结构（草案）

```
ipi-guard/
  PROJECT_SPEC.md  CLAUDE.md  IMPLEMENTATION_PROMPTS.md  README.md  CHANGELOG.md
  docs/项目书.md  docs/DECISIONS.md  docs/DATA_CARD.md  docs/reports/
  data/seed/            intents.jsonl  hosts.jsonl  hard_negatives.jsonl
  src/ipiguard/         guard.py  chunking.py  cli.py  server.py  download.py
  training/             build_data.py  contamination.py  baselines.py  train.py  export_onnx.py
  eval/                 run_gates.py  verify.py  rows/
  tests/
```
