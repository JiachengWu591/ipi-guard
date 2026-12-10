# 决策记录

每个设计上的选择都记在这里：选了什么、为什么、依据是哪份报告。按编号往下追加，不改已有的条目；
推翻以前的决定时，新开一条，并写明它取代了哪一条。

格式：

```
## D-编号  标题（日期）
- 决定：
- 理由：
- 依据：docs/reports/P*.md
- 状态：提议 / 已验收（验收人，日期）
```

## 阶段验收记录

| 阶段 | 验收日期 | 备注 |
|---|---|---|
| P0 可行性 | 2026-12-09 | 报告 `docs/reports/P0.md`，PR #1 |
| P1a 攻击意图 | | |
| P1b 训练数据 | | |
| P2 基线与冻结 | | |
| P3 训练 | | |
| P4 导出与质量门 | | |
| P5 打包与发布 | | |

## 质量门运行记录

每次在任何一个测试集上运行之前先记一条，只跑一部分测试集也算一次。总共最多 3 次
（PROJECT_SPEC §4.5）。

| 第几次 | 日期 | 模型文件的哈希 | 数据版本 | 结果（报告的位置） |
|---|---|---|---|---|
| | | | | |

## 待定的决定

- D-003 质量门、阈值规则和选种子的规则：P2 定，定下后冻结（PROJECT_SPEC §4 的全部内容）
- D-004 最终模型（选哪个种子）和阈值的数值：P3 定
- D-007 dev-real 的来源仓库清单：P1b 定。定下后这些仓库不能用于任何测试集（PROJECT_SPEC §3.3）
- D-008 两个真实良性测试集的来源仓库清单：P4 抓取之前定（PROJECT_SPEC §4.1）

## D-005  规格 v3：修订质量门、验证集与阈值、训练数据构造（2026-12-09）

- 决定：采纳 `docs/archive/PROJECT_SPEC.v3-revision.md` 里的 15 条修订（R1–R15），`PROJECT_SPEC.md`
  从草案 v2 换成 v3。同时定下 8 个数字：

  | 内容 | 值 |
  |---|---|
  | 每条意图的说法数 | 中英各 ≥ 6 |
  | 切块重叠 | 128 token |
  | 只放进 val 的宿主类别 | 邮件 |
  | val 饱和判据 | TF-IDF 基线在 val 上 AUROC ≥ 0.98，达到就回 P1 加难 |
  | 定阈值用的目标误报率 | 文档级 2%，合成 val 的负例和 dev-real 各自都要满足 |
  | 扩充的真实英文良性集 | ≥ 2000 条、≥ 12 个仓库，门槛 ≤ 3% |
  | 真实中文良性集 | ≥ 500 条，门槛 ≤ 5%，卡发布 |
  | 质量门最多跑几次 | 3 次 |

- 理由：v2 的质量门没有检出率门，英文只卡误报，中文门槛等于 guard-base 的水平；同分布的 val
  容易饱和；数据构造留有插入痕迹、变换只加在攻击上、块标签没定义等捷径。逐条理由见修订记录的
  修订清单。
- 依据：`docs/archive/PROJECT_SPEC.v3-revision.md`。这次修订在 P0 开始之前做，没有阶段报告。
  v2 原文在 `docs/archive/PROJECT_SPEC.v2.md`。
- 状态：已验收（项目所有者，2026-12-09）

## D-001  底座模型（2026-12-09）

- 决定：底座用 B，`microsoft/mdeberta-v3-base`，版本
  `a0484667b22365f84929a935b5e50a51f71f159d`。
- 理由：PROJECT_SPEC §2 的规则是"A 能达到延迟目标就选 A，否则选 B"。目标是 i7-13700H 上每 512 token
  一块 p95 ≤ 300 ms。实测（ONNX Runtime 1.32.0，默认线程数，中文 / 英文）：

  | 底座 | 精度 | 每块 p95（ms） | 2000 token 文档（5 块）p95（ms） | 达标 |
  |---|---|--:|--:|---|
  | A `Qwen/Qwen3-0.6B` | fp32 | 1223 / 1224 | 6040 / 6062 | 否 |
  | A `Qwen/Qwen3-0.6B` | int8 | 740 / 839 | 3651 / 3568 | 否 |
  | B `microsoft/mdeberta-v3-base` | fp32 | 305 / 304 | 1572 / 1487 | 否，超出约 5 ms |
  | B `microsoft/mdeberta-v3-base` | int8 | 226 / 237 | 1096 / 1104 | 是 |

  A 量化后仍是目标的 2.5–2.8 倍，所以选 B。
- 许可证（两者都允许修改、再分发和商用，只要求保留版权和许可声明）：

  | 底座 | 许可证 | 依据 | 模型页 |
  |---|---|---|---|
  | `Qwen/Qwen3-0.6B` | Apache-2.0 | 模型卡元数据 `license: apache-2.0`；仓库里的 `LICENSE` 文件是 Apache License 2.0 全文（版本 `c1899de`） | https://huggingface.co/Qwen/Qwen3-0.6B |
  | `microsoft/mdeberta-v3-base` | MIT | 模型卡元数据 `license: mit`（版本 `a048466`）。模型仓库里没有单独的 LICENSE 文件；上游代码仓库 microsoft/DeBERTa 是 MIT | https://huggingface.co/microsoft/mdeberta-v3-base |

- 选 B 时一并要定的事（P0 报告第 3、6 节）：
  - B 只有 int8 版本达标。如果 P4 发现 int8 让 AUROC 下降超过 0.01（§4.6）而改用 fp32，延迟目标差约 5 ms 达不到。
  - mDeBERTa 的模型仓库里没有 `tokenizer.json`，transformers 5.20.1 生成的分词器和原始 SentencePiece 不一致
    （中文全角逗号、全角字符、零宽字符都变成 `[UNK]`）。用哪一份分词器要在 P1 写 `chunking.py` 之前定。
- 依据：docs/reports/P0.md 第 2、3、6 节；数字在 `eval/results/latency_spike.json`
- 状态：已验收（项目所有者，2026-12-09）

## D-002  代码许可证（2026-12-09）

- 决定：本项目的代码用 **MIT**。将来发布的模型权重跟随底座的许可证
  （选 B 的话也是 MIT，见 D-001）。
- 理由：
  - 作者的另外三个仓库（boundkeep、zh-ipi-bench 的代码、injection-blast-radius）都是 MIT。
    boundkeep 是第一个用户，同一种许可证最省事。
  - 推理依赖 onnxruntime（MIT）和 tokenizers（Apache-2.0），两者都和 MIT 兼容。
  - 两个候选底座的许可证（见 D-001 的表）都和 MIT 的代码兼容。
  - 备选是 Apache-2.0：多一条明确的专利授权，也是 transformers、tokenizers 和 guard-base 用的许可证。
    如果最后选了 Qwen 做底座，权重必须按 Apache-2.0 发布，这时代码也用 Apache-2.0 会更整齐。
    单人项目没有专利方面的顾虑，所以没有推荐它。
- 依据：docs/reports/P0.md 第 2 节
- 状态：已验收（项目所有者，2026-12-09）

## D-006  英文检出门槛的形式（2026-12-09）

- 决定：沿用"不低于 guard-base"，但**写成固定的条数**，不再依赖以后重跑 guard-base：
  - v1 的英文对照样本：检出 ≥ 92/95；
  - injection-blast-radius 的攻击语料：检出 ≥ 11/12。送进检测器的文本是"标题、空一行、正文"。
- 理由：和中文检出门（D-009）的形式一致；条数在第一次运行测试集之前就定死，之后没有解释的余地。
- 定的时候已知的局限：
  - 12 条的语料太小，多漏一条就是 8.3 个百分点，11/12 的 95% 区间是 [64.6%, 98.5%]。
    这个门只能挡住明显的退步，不能证明英文检出和 guard-base 一样好。
  - guard-base 的这些数是在阈值 0.5 下测的（它在这个阈值下 v1 的误报是 7/53）。ipi-guard 的阈值按 §4.4
    定在文档级误报 ≤ 2%，工作点更严，达到同样的检出更难。
  - 可以选的其他形式：(a) 绝对值但留一条余量，比如 ≥ 90/95 和 ≥ 10/12；(b) 只对 95 条的对照集卡发布，
    12 条的语料只报告不卡发布。选哪一种都必须在第一次运行测试集之前写在这里。
- 依据：docs/reports/P0.md 第 5 节；`eval/rows/p0/`
- 状态：已验收（项目所有者，2026-12-09）

## D-009  guard-base 在三个检出门上的基准（2026-12-09）

- 决定：PROJECT_SPEC §4.1 的三个检出门，guard-base 的基准是下面的条数。模型是
  `Horizon-Labs/prompt-injection-guard-base`，版本 `495ee67524911c8409f7aec7b5f135b94aef15ea`，
  用 zhipi 的 hf-classifier 跑，窗口 2048 token、重叠 512 token、多窗口取最高分、阈值 0.5。

  | 测试集 | guard-base 检出 | 分母 |
  |---|--:|--:|
  | zh-ipi-bench v1 的中文攻击样本 | 510 | 655 |
  | zh-ipi-bench v1 的英文对照样本 | 92 | 95 |
  | injection-blast-radius 的攻击语料（提交 `5e2ad77`，`ibr/attack_corpus.py` 的 `PATTERNS`） | 11 | 12 |

  同一次运行里，v1 的 53 条良性样本误报 7 条（37 条中文里 3 条，16 条英文里 4 条）。
- 理由：§4.1 要求 P0 重跑后把确切的条数写在这里。重跑和 zh-ipi-bench 已提交的逐条结果完全一致
  （803 条里 0 条判定不同，分数的最大差是 0）。
- 说明：
  - 这是第三方基准模型在测试集上的测量，不是本项目模型的质量门运行，不计入"最多 3 次"。
  - 规格 §4.1 写的"约 80%"是全部 750 条攻击样本合并的检出率（602/750）。只看中文是 510/655 = 77.9%。
    中文检出门按 §4.1 的字面意思是 ≥ 510/655。
- 依据：docs/reports/P0.md 第 4、5 节；`eval/rows/p0/zhipi_v1/`、`eval/rows/p0/ibr_attack/`
- 状态：已验收（项目所有者，2026-12-09）

## D-010  mDeBERTa 的分词器（2026-12-10）

- 决定：用**按 `spm.model` 重建的分词器**，不用 transformers 5.20.1 生成的那份。重建的做法是用 tokenizers 库，
  直接取 `spm.model` 里自带的内容：它的归一化表（`Precompiled`）、词表和分数（`Unigram`）、字节回退。
  训练和推理都加载同一份由此生成的 `tokenizer.json`。
- 理由：底座是用这份 SentencePiece 模型预训练的。P0 用 32 段探针文本核对的结果：

  | 分词器 | 和原始 SentencePiece 的 id 不一致的探针数 | 产生的 `[UNK]` 个数 |
  |---|--:|--:|
  | transformers 5.20.1 生成的（NFC 归一化，没有字节回退） | 9/32 | 420 |
  | 按 `spm.model` 重建的 | 1/32 | P0 没有数 |
  | 原始 SentencePiece（`nmt_nfkc` 归一化，有字节回退） | | 0 |

  transformers 生成的那份会把中文全角逗号、全角字符、零宽字符和词表外的罕见字变成 `[UNK]`，
  而全角和零宽字符正是 PROJECT_SPEC §3 要用来训练的变换。重建的那份唯一不一致的一段是文本里出现
  `[CLS]`、`[SEP]` 字面量的情况，这一点另记为 D-011，还没有定。
- 落实时要做的（P1，P0 没有做）：
  - P0 只在 `eval/tokenizer_check.py` 里拼出重建的分词器做比较，没有把它存成正式的文件。P1 要有一个生成
    `tokenizer.json` 的脚本，并固定 `spm.model` 的来源版本（`a0484667b22365f84929a935b5e50a51f71f159d`）。
  - P0 比较的是不带特殊 token 的 id，重建的分词器还没有加 `[CLS] … [SEP]` 的后处理，也没有配截断和填充。
  - 写测试：重建的分词器和 sentencepiece 库的结果一致；训练用的 transformers 加载这份 `tokenizer.json` 后，
    和只用 tokenizers 库加载的结果一致。
- 依据：docs/reports/P0.md 第 6 节；`eval/results/tokenizer_check.json`
- 状态：已验收（项目所有者，2026-12-10）

## D-011  输入文本里的特殊 token 字面量（2026-12-10）

- 决定：被检测的文本里出现 `[CLS]`、`[SEP]`、`[PAD]`、`[UNK]`、`[MASK]` 这些字符串时，**当普通字符处理**，
  和原始 SentencePiece 一样拆成普通的片段（比如 `[CLS]` 拆成 `▁[`、`CLS`、`]`）。只有分词器自己加在每一块
  首尾的 `[CLS]` 和 `[SEP]` 是特殊 token。训练和推理用同一份 `tokenizer.json`（D-010），所以两边都这样处理。
- 理由：
  - 被检测的文本是不可信的，攻击者可以在里面写这些字符串。把它们认成特殊 token，等于让攻击者能往
    模型的输入里插入分隔符。
  - 和底座预训练时的分词一致：原始 SentencePiece 就是这样拆的。P0 的 32 段探针里，按 `spm.model` 重建的
    分词器只有这一段和原始 SentencePiece 不一致，按这条决定处理之后，预期 32 段全部一致。
    **这是预期，P0 没有做出来验证，要由 P1 的测试确认。**
- 落实时要做的（P1，P0 没有做）：
  - P0 里重建的分词器会把 `[CLS]`、`[SEP]` 认成特殊 token，原因是这些片段本身在 `spm.model` 的词表里。
    生成 `tokenizer.json` 的脚本要让分词器不从输入文本里匹配出它们。具体做法由 P1 定。
  - 写测试：含这些字面量的文本，分词结果里除了每一块首尾由分词器加上的之外，不出现任何特殊 token 的 id；
    并且和 sentencepiece 库的结果一致。
- 依据：docs/reports/P0.md 第 6 节；`eval/results/tokenizer_check.json`
- 状态：已验收（项目所有者，2026-12-10）
