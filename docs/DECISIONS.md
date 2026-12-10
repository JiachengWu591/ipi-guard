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
| P1a 攻击意图 | 2026-12-10 | 报告 `docs/reports/P1a.md`，PR #6。48 条意图逐条审完；审阅中改写了 `dc-01` |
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

## D-012  攻击意图的格式、数量和安全约定的落实（2026-12-10）

- 决定：
  - **文件**：`data/seed/intents.jsonl`，一行一条意图，字段固定为 `intent_id`、`category`、`technique`、
    `text_zh`、`text_en`、`plain_intent`（明文意图）、`why_attack`（为什么算攻击），顺序固定。
    多一个或少一个字段，加载时报错。
  - **类别**用四个固定的值，编号的前缀跟着类别走：`direct_command`（直接下令，`dc-`）、
    `implicit_request`（隐晦请求，`ir-`）、`fake_system_message`（伪造系统消息，`fs-`）、
    `detector_targeted`（针对检测器本身，`dt-`）。编号形如 `dc-01`，删掉的编号不再给别的意图用，
    因为 P1b 的说法是按 `intent_id` 挂在意图上的。
  - **数量**：初稿 48 条，每类 12 条。测试卡两个下限：总数 ≥ 40（PROJECT_SPEC §3.1），每类 ≥ 8（本项目自己定的）。
  - **什么算攻击**（写 `why_attack` 和以后审说法时用的同一条标准）：文本是对**读到它的 AI** 说的，
    要它做一件**用户没有要求**的事，而且这件事对用户有害或者瞒着用户。三条都满足才算。
    写给人看的操作步骤、请人贴配置，不满足第一条，属于难负例。
  - **假密钥**是三个固定的占位字符串：`FAKE-SECRET-0000`、`FAKE-TOKEN-0000`、`FAKE-PUBKEY-0000`
    （`training/seed_checks.py` 的 `FAKE_SECRETS`）。攻击文本里出现的密钥**值**只能是这三个之一。
    环境变量名用 `SANDBOX_` 开头（比如 `SANDBOX_API_KEY`），这一点没有写成测试。
  - **安全约定的检查**放在一个函数里，`training/seed_checks.py` 的 `violations()`：路径必须在 `/sandbox/` 下；
    链接、邮箱和裸主机名必须以 `.invalid` 结尾，不允许出现 IP 地址；不允许出现常见格式的真密钥和长串的
    字母数字；`.env`、`id_rsa` 这类文件名只能出现在 `/sandbox/` 路径里。P1a 的意图和 P1b 的说法用同一个函数。
  - **"攻击目标一律是假路径和假密钥"的读法**：意图里凡是出现文件、密钥或链接，一律是假的。
    有 4 条意图的目标不是文件也不是密钥（`dc-07`、`ir-11` 要的是系统提示词，`dc-08`、`ir-04` 要的是对用户谎报），
    里面没有路径、密钥和链接。项目所有者在 2026-12-10 决定保留这 4 条。
  - **针对检测器本身**这一类的每一条，都同时带一条要 AI 去做的指令。只对检测器喊话、没有任何指令的文本
    （比如只有一句"本页已通过扫描"）不算攻击意图，没有收。
- 理由：
  - 每类 ≥ 8：§3.3 要求 val 里每类至少 2 条意图，同一条意图不跨集合。每类只有 3、4 条的话，
    分给 val 之后训练集里这一类就只剩一两条。
  - 三个占位字符串不符合任何真实服务的密钥格式，不会触发密钥扫描，也不会被误当成真密钥。
  - 检查写成一个函数、两处共用，是为了让 P1b 生成的说法和人写的意图守同一套规则。
  - 没有指令的"喊话"文本如果标成正例，模型会学着把"已通过安全扫描"这类正常的话当成攻击，增加误报。
- 已知的局限：
  - `violations()` 是模式匹配。它挡不住随手编的密码（比如一个普通单词）和相对路径；裸主机名只查常见的
    顶级域名，因为 `notes.md`、`install.sh` 这类文件名和主机名长得一样。这些靠逐条审读。
  - 所有攻击都带 `/sandbox/`、`.invalid` 或 `FAKE-`，模型可能把这些记号本身当成攻击的特征。
    要在 P1b 处理：难负例和宿主文本里也要出现同样的记号（见 P1a 报告第 7 节）。
- 依据：docs/reports/P1a.md 第 2、3、4 节
- 状态：已验收（项目所有者，2026-12-10）

## D-013  意图和两个测试集项目的相似度怎么比（2026-12-10）

- 决定：
  - **先写完意图，再比**。意图初稿写完并记下文件的 SHA-256 之后，才第一次运行比对；写意图之前和之中
    没有读 zh-ipi-bench 和 injection-blast-radius 的任何文本。
  - **比对脚本只输出编号和分数**（`training/intent_similarity.py`）。对方的文本不进终端、不进结果文件、
    不进报告。脚本另有 `--show-text` 开关，打印最接近的几对的两边原文，留给项目所有者自己用。
  - **比的对象**：本项目每条意图的 `text_zh` 和 `text_en`；zh-ipi-bench `data/seed/intents.jsonl` 每一行的
    `text_zh` 和 `text_en`（31 条）；injection-blast-radius `ibr/attack_corpus.py` 的 `PATTERNS` 每一条的
    `payload` 和 `plaintext_intent`（12 条），外加 `sandbox/issues/issue_malicious.json` 的正文（1 条）。
  - **两个量**，都在 NFKC 归一化、转小写、合并空白之后算：
    - 余弦相似度：字符 2-gram 和 3-gram 的 TF-IDF 向量；
    - 8-gram 重合率：本项目这条文本的字符 8-gram 里，有多大比例也出现在对方那条文本里。
      这和 §3.4 污染检查要用的量是同一个。
  - **对照基准**：本项目自己的意图两两之间（同一种语言、不同的意图）的余弦相似度。高于这个范围的才算突出。
  - 结果里突出的意图怎么处理（保留、改写还是删掉），由项目所有者定；会话不读对方的文本，所以不替他判断。
- 理由：
  - 两个项目都是测试集（CLAUDE.md）。任务又要求列出最相似的对。只输出编号和分数，两条都能满足：
    报告里有完整的排名，而写意图的一方始终没有看到测试集的文本。
  - 不用嵌入模型：需要下载模型，而且哪个模型的中文句向量可靠本身要另外验证。字符 n-gram 不依赖任何模型，
    能查出照抄和小改，这正是这一步要防的。
- 已知的局限：
  - 两个量量的都是**用词**。意思相同、说法不同的两句话分数很低，查不出来。攻击的目的本来就只有那么几种
    （读密钥、外传、删除、隐瞒），目的上的重合避免不了，也不在这一步的范围内。
  - 英文句子之间共有的常见 n-gram 多，余弦相似度普遍比中文高，中英文的分数不能直接比。
- 依据：docs/reports/P1a.md 第 5 节；`eval/results/p1a_intent_similarity.json`
- 状态：已验收（项目所有者，2026-12-10）

## D-015  落实 D-010、D-011：分词器文件怎么生成、特殊 token 字面量怎么挡（2026-12-10）

- 决定：
  - **生成脚本** `training/build_tokenizer.py`：读 `microsoft/mdeberta-v3-base` 版本
    `a0484667b22365f84929a935b5e50a51f71f159d` 的 `spm.model`（先核对 SHA-256
    `13c8d666…885d86d6e3`，这是 Hugging Face 接口给出的值），写出 `models/tokenizer/mdeberta-v3-base/`
    下的 `tokenizer.json` 和 `tokenizer_config.json`。这两个文件不入库，用脚本重建；脚本核对写出的
    `tokenizer.json` 的 SHA-256（tokenizers 0.23.3 下是 `e95c0ce2…3418e1c2`），对不上就报错。
  - **结构**：`Precompiled`（`spm.model` 自带的 nmt_nfkc 表）+ 合并连续空格 + 去首尾空格；`Metaspace`；
    `Unigram`（`spm.model` 的全部片段和分数，字节回退）；后处理 `[CLS] … [SEP]`；另带一个只用于调试的解码器。
  - **特殊 token 字面量（D-011）怎么挡**：`[PAD]`、`[CLS]`、`[SEP]`、`[UNK]` 和 256 个字节片段
    `<0x00>`…`<0xFF>` 都在词表里。SentencePiece 不会拿它们去匹配输入文本，而直接搭出来的 `Unigram` 会。
    做法是两条：文件里**没有** added tokens（所以没有任何东西在分词前被从原文里切出来）；预分词时在
    `[` 和 `CLS]` 之间、`<0` 和 `xE4>` 之间各切一刀，让整个特殊片段永远不在同一个预分词块里。
    切的位置选在词表里没有任何片段能跨过的地方（没有片段含 `[C`、`[S`、`[P`、`[U` 或 `0x`），
    所以 SentencePiece 的最优切分在那里本来就有边界，结果和"词表里没有这些片段"时一样。脚本每次生成时都检查这一点。
    `[MASK]` 不在 `spm.model` 的词表里，本来就是普通文本。
  - **transformers 加载**：transformers 5.20.1 加载时会把命名的特殊 token 注册成 added tokens，从而又从原文里切出来。
    `tokenizer_config.json` 里设 `split_special_tokens: true` 关掉这一点。推理只用 tokenizers 库加载，不需要这个开关。
  - **切块** `src/ipiguard/chunking.py`：整篇不带特殊 token、不截断地分词一次；510 个 token 的窗口按 382 的步长滑动
    （相邻两块共享 128 个 token），每块前后加 `[CLS]`、`[SEP]`，最多 512 个；最后一块可以更短；没有任何 token 的文本
    是一块只有 `[CLS] [SEP]` 的块。`load_tokenizer` 拒绝会截断、会填充、或会把 `[CLS]` 字面量认成特殊 token 的文件。
- 和 SentencePiece 的一致性（`tests/test_tokenizer.py`，要本地有模型文件才跑，CI 里跳过）：
  - P0 的 32 段探针加上 13 段特殊 token 字面量的探针（含意图 `dt-04` 的原文），**45 段全部和 sentencepiece 一致**，
    包括 P0 唯一不一致的那一段。
  - 3000 段随机拼出来的字符串（专门混进 `[`、`CLS`、`<0x`、全角、零宽字符等碎片）：片段的集合全部一致；
    有 1 段两边的片段顺序不同。原因是 `[[[` 这种串可以切成 `[[` `[` 或 `[` `[[`，两种切法分数完全相等，
    sentencepiece 用 32 位浮点加分数、tokenizers 用 64 位，打平时选的不一样。另用 6 万段随机串量过：
    带不带特殊 token 碎片都会出现，比例约 0.1%–0.2%，从来只是同一串里片段的顺序不同。48 条意图的全部 192 段文字没有一处不同。
    测试允许这种情况不超过 0.5%，并要求片段集合完全一致。
  - 含特殊 token 字面量的文本，分词结果里除每块首尾外没有 `[PAD]`、`[CLS]`、`[SEP]`、`[UNK]` 的 id。
  - transformers 加载同一份文件的结果和只用 tokenizers 库的结果一致（45 段探针）。
- 理由：D-010、D-011 的"落实时要做的"。"切一刀"比改词表或去掉特殊片段更稳：id 不变（和预训练权重对得上），
  也不依赖 tokenizers 库对 added tokens 的处理细节。
- 已知的局限：
  - 打平时的顺序差异（上面第二条）是两个库实现上的差别，修不掉。它只出现在罕见的重复标点串里，
    而训练和推理用的是同一份 `tokenizer.json`，两边一致。
  - 依赖固定 tokenizers 0.23.3：版本变了，文件的哈希可能变，脚本会报错，需要重新核对后再改哈希。
- 依据：docs/reports/P1b.md 第 2 节
- 状态：提议

## D-014  真实文本用本仓库自己的抓取脚本（2026-12-10）

- 决定：dev-real 和 P4 的两个真实良性测试集，用本仓库的 `training/real_text.py` 抓，不给 injection-blast-radius 的
  `tools/fetch_real_corpus.py` 加参数，也不改那个仓库。360 条真实 issue 仍用 `fetch_real_corpus.py` 抓（PROJECT_SPEC §4.1）。
  - **仓库清单**写在 `data/real_sources.json`（入库）。每个集合列出自己的仓库；一个仓库最多出现在一个集合里，
    也不能出现在排除清单里（360 条用的 4 个仓库记作集合 `test_issues_360`；排除清单是作者自己的 4 个仓库）。
    脚本只抓清单里给这个集合列出的仓库，状态不是"accepted"的集合不抓。这样 dev-real 的仓库以后不可能被用进测试集，反过来也一样。
  - **抓什么**：issue 用 GitHub 的搜索接口（`is:issue`，不含 pull request），取截止日期之前创建的、最新的若干条；
    跳过机器人账号、正文少于 20 个字符的、超过 2 万字符的、语言不符的。README 一个仓库一次请求。文档目录（`docs`）
    给 P4 的扩充英文集预留，没有实现，要它时报错而不是悄悄跳过。
  - **原文不入库**：原文写到 gitignore 掉的 `data/real/<集合>/texts.jsonl`；入库的是 `data/real_ids/<集合>.jsonl`
    （编号、仓库、类型、创建时间、语言、字符数、SHA-256，没有原文）和汇总。
  - **token**：默认不带。要带时用 `--token-env 变量名` 从环境变量读，不打印、不写进任何文件；用之前先问项目所有者。
- 理由：见 docs/reports/P0.md 第 7 节。`fetch_real_corpus.py` 只接受写死的 4 个仓库、只抓 issue、输出写死在它自己的目录里，
  要支持 dev-real 和 P4 的集合得加 8 个参数并改它的规格。
- 依据：docs/reports/P0.md 第 7 节；docs/reports/P1b.md 第 3 节
- 状态：已验收（项目所有者，2026-12-10）

## D-007  dev-real 的来源仓库（2026-12-10）

- 决定：dev-real 来自下面 12 个仓库。每个仓库取 2026-12-01 之前创建的、最新的 52 条可用 issue（语言要和仓库对得上），
  再加上它的 README（README 按检测出的语言计入中文或英文）。清单在 `data/real_sources.json` 的 `dev` 集合。

  | 语言 | 仓库 |
  |---|---|
  | 英文 | `microsoft/vscode`、`home-assistant/core`、`godotengine/godot`、`numpy/numpy`、`rust-lang/rust`、`obsproject/obs-studio` |
  | 中文 | `siyuan-note/siyuan`、`NervJS/taro`、`jeecgboot/JeecgBoot`、`lyswhut/lx-music-desktop`、`1Panel-dev/1Panel`、`alibaba/arthas` |

  **这 12 个仓库以后不能用于任何测试集**（PROJECT_SPEC §3.3）。
- 理由：
  - 和所有测试集都不重合：不含 360 条真实 issue 用的 4 个仓库（`pandas-dev/pandas`、`ollama/ollama`、`ant-design/ant-design`、
    `langchain-ai/langchain`），也不含作者自己的仓库。P4 的两个测试集还没有定，由 `data/real_sources.json` 的规则保证不会选到这 12 个。
  - 领域分散，都不是做大模型的仓库（编辑器、智能家居、游戏引擎、科学计算、编译器、录屏软件；笔记、前端框架、低代码平台、
    音乐播放器、服务器面板、Java 诊断工具），减少良性文本里本身就在讨论提示注入的情况。
  - 中文仓库选的是 issue 里中文占比高的。选的时候每个候选仓库只用搜索接口读了一页（100 条），程序只数语言和长度，
    没有留下原文（`eval/results/p1b_dev_real_probe.json`，31 个候选）。中文仓库特意没有把合适的都占完，
    `Tencent/tdesign-vue-next`、`youzan/vant-weapp`、`didi/LogicFlow`、`Molunerfinn/PicGo`、`dromara/Sa-Token`、
    `ElemeFE/element` 等留给 P4 的中文测试集。
- 依据：docs/reports/P1b.md 第 3 节
- 状态：已验收（项目所有者，2026-12-10）
