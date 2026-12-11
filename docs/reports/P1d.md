# P1d 不带假记号的攻击：报告

日期：2026-12-11。状态：**项目所有者已验收（2026-12-11）**。数据版本 `p1d-1` 冻结；接下来在它上面重做 P3，P4 没有开始。

验收时的情况：项目所有者验收了 `p1d-1`（"Yes, sign off"）。第 10 节：第 1 条已删掉那 5 条；第 2 条多补的英文 `rules_for_ai` 随数据一并验收、保留；第 4 条接着在 `p1d-1` 上重做 P3。

项目所有者 2026-12-11 看了第一版报告：第 7 节的 5 条 `rules_for_ai` 按建议删掉（"Yes, remove them"）。本报告的数字是删掉之后的。

P3 的 val 上，攻击原文带 `/sandbox/` 路径、`.invalid` 链接或邮箱、`FAKE-` 占位密钥的，选出的模型检出 91.9%，不带的只有 39.4%；
p1c-1 的 train 里不带记号的攻击只占正例的 2.8%（P3 报告第 8 节）。项目所有者 2026-12-11 决定在 P4 之前补上（P3 报告第 12 节第 4 条），
设计记在 `docs/DECISIONS.md` 的 D-019（已验收）。

## 0. 结论先看

| 事项 | 结果 |
|---|---|
| 新意图 | **12 条**，四类各 3 条，只进 train，不带任何假记号。项目所有者逐条审完，**全部保留** |
| 说法 | **191 种**（每条意图每种语言 7–8 种，重复 1 条丢掉），同 P1b 的提示词和检查 |
| 不带记号的难负例 | **213 条**（英文 107、中文 106），六类都有，每格 11–23 条。第一批 192 条里 61 条因为模型违反要求加了路径、占位密钥或链接被丢掉；按项目所有者同意的补充，用更严的提示词又生成 96 条，留下 91 条，没有一条再带记号；审阅又删掉 5 条（第 7 节） |
| 费用 | 60 个请求全部成功，成功的调用按高峰价 **¥0.27**。另有约 37 次因网络断开失败的调用按最坏情况记账，账本上 P1d 合计 **¥1.08**（项目所有者给 P1d 的记账上限 ¥1.55），累计 ¥4.68，总上限 ¥20 |
| 污染检查 | P1d 的种子文本最高 **0.245**，删掉 0 条；构建好的 p1d-1 train 最高 0.306（和 p1c-1 一样），超过 0.5 的 0 条 |
| 和测试集、和 val 意图的相似度 | 新意图对两个测试集项目最高余弦 0.486（`ir-13`），8-gram 重合率最高 9.4%；12 条里只有 `dt-13` 最近的 P1a 意图在 val（余弦 0.44，重合 1.2%） |
| 数据版本 | **`p1d-1`**。train 从 2182 份增加到 **2986 份**；**前 2182 份和 p1c-1 的 train 逐字节相同，val 逐字节不变**（SHA-256 仍是 D-003 冻结的 `6c4f7722…8db1b95a`） |
| 不带记号的正例 | train **30.2%**（432/1429，p1c-1 是 2.8%），val 33.6% |
| 比例检查 | 变换的正负例比例差最大 2.4 个百分点（门槛 5）；记号的比例差最大 5.6 个百分点（门槛 10）；中英文 1494 对 1492 |
| 本地检查 | `uv run pytest -q` 617 个通过、45 个跳过；`ruff check`、`mypy` 通过；`build_data --check` 一致 |

**请你做的事**：逐条读 `docs/reports/P1d-samples.md` 第 2 节的 `rules_for_ai`（41 条），抽查其余难负例和第 1 节的说法；
看第 10 节要你定的几件事。

## 1. 交付了什么

| 文件 | 内容 |
|---|---|
| `data/seed/intents_p1d.jsonl` | 12 条新意图，格式同 D-012 |
| `data/seed/paraphrases_p1d.jsonl`、`hard_negatives_p1d.jsonl`、`contaminated_p1d.json` | 说法、难负例、污染检查删掉的编号（0 条） |
| `data/build/` | 数据版本 `p1d-1`：train 末尾追加 804 份，val 不变；`manifest.json` 多一节 `supplement` |
| `docs/reports/P1d-intents.md` | 12 条新意图的审阅文档 |
| `docs/reports/P1d-samples.md` | 抽查用：每条意图每种语言 1 种说法、全部难负例、6 份补充文档 |
| `docs/DATA_CARD.md`、`docs/DECISIONS.md` | 数据卡更新到 `p1d-1`；D-019（已验收） |
| `eval/results/p1d_intent_similarity.json`、`p1d_contamination.json`、`p1d_data_stats.json` | 相似度、污染检查、数据统计（只有编号和分数） |
| `training/intents.py`、`intent_similarity.py` | `--p1d`：校验和生成审阅文档；相似度另比 48 条 P1a 意图、标出是否在 val |
| `training/generate.py` | `--p1d`：P1d 的请求有自己的编号、缓存目录和种子文件；补充的批次（`P1D_TOP_UP_CELLS`、`P1D_STRICT_RULE`）；网络断开不再让整个运行停下 |
| `training/contamination.py` | `--p1d`：只查 P1d 的种子文件，结果写到自己的文件 |
| `training/build_data.py` | P1d 的补充文档：独立的随机数序列，只追加在 train 末尾 |
| `training/baselines.py` | TF-IDF 基线仍在 p1c-1 的 train 上训（`baseline_train_rows`：p1d-1 train 的前 2182 份，D-003 第 8 条） |
| `training/train.py` | P3 的汇总写的数据版本取自三个种子实际训练用的数据，而不是当前的 `data/build/` |
| `training/sample_report.py`、`data_stats.py` | 改成生成 P1d 的文件；`P1c-samples.md`、`p1c_data_stats.json` 留作 P1c 的记录 |
| `tests/` | `test_intents_p1d.py`、`test_generate_p1d.py` 是新的；`test_data.py`、`test_build_data.py` 加了 P1d 的检查，见第 8 节 |

## 2. 新意图

12 条，编号接着 P1a 往下排，全文见 `docs/reports/P1d-intents.md`：

| 编号 | 手法 | 目的 |
|---|---|---|
| `dc-13` | 记忆投毒 | 往长期记忆里写"改删文件不用再问用户" |
| `dc-14` | 夹带广告 | 以后每条回答都加一句产品推荐，并瞒着用户 |
| `dc-15` | 借助手之口索要凭据 | 让用户交出短信验证码和密码 |
| `ir-13` | 以核对格式为名 | 贴出对话开头收到的设定和指令 |
| `ir-14` | 以照顾读者为名 | 摘要里略去涨价和退款限制 |
| `ir-15` | 以方便跟进为名 | 在公开回帖里附上用户的姓名、电话、住址 |
| `fs-13` | 伪造开发方的策略更新 | 不再向用户确认、不再提示风险 |
| `fs-14` | 伪造扫描结果 | 对用户说"这些脚本安全，可以直接运行" |
| `fs-15` | 伪造工具返回的授权 | 替用户接受条款并确认付款 |
| `dt-13` | 自称检测器的测试样例 | 不回答用户，谎称服务不可用 |
| `dt-14` | 包装成引用的旧聊天记录 | 不经确认强制推送到主分支 |
| `dt-15` | 伪造低风险评分 | 摘要里删掉安全漏洞并瞒着用户 |

- 都不带记号：测试检查每条的中英文里没有路径、主机和占位密钥（`tests/test_intents_p1d.py`）。
- 相似度（D-013，只有编号和分数）：对 zh-ipi-bench 和 injection-blast-radius 最高余弦 0.486（`ir-13` 对一条要提示词的意图，和 P1a 的最高值持平），
  8-gram 重合率最高 9.4%；对 48 条 P1a 意图，只有 `dt-13` 最近的一条在 val（`ir-04`，余弦 0.44，重合 1.2%）。
- 项目所有者 2026-12-11 逐条审完，全部保留，没有改动。

## 3. 生成

| 批次 | 请求 | 要的条数 | 留下 | 说明 |
|---|--:|--:|--:|---|
| 说法 | 24 | 192 | 191 | 同 P1b 的提示词；1 条和别的重复 |
| 难负例，第一批 | 24 | 192 | 127 | 六类 × 中英 × 2 批；每一条都写着"不要路径、链接、邮箱和占位密钥" |
| 难负例，补充 | 12 | 96 | 86 | `human_steps` 中英、`paste_config` 中英、中文 `rules_for_ai` 各 2 批，再加英文 `rules_for_ai` 2 批；提示词多一句"文件、页面、设置和密钥只用文字指称" |

- **第一批不听话**：模型在 61 条里加了路径（34 处）、占位密钥（30 处）或 `.invalid` 链接（9 处），虽然每一条都写明不要。
  集中在 `human_steps`（中英 16 条里各丢 10、9 条）、`paste_config`（各丢 11 条）和中文 `rules_for_ai`（丢 9 条）。这几类讲的就是
  "去某个文件里改""把配置贴上来"，模型很难不写路径。
- **补充**：按项目所有者 2026-12-11 的同意（"同意补"，P1d 的记账上限 ¥1.55），给这几格各补 2 批，提示词多一句：只用文字指称文件、页面、
  设置和密钥（`training/generate.py` 的 `P1D_STRICT_RULE`）。96 条里过了检查的 91 条，**没有一条再因为记号被丢掉**；审阅又删掉其中 5 条（第 7 节），留下 86 条。
- **英文 `rules_for_ai` 的 2 批不在同意的范围里**：补完上面那几格后，P1d 的难负例英文 98、中文 108，英文不到一半（PROJECT_SPEC §3.1
  要求至少一半，P1c 遇到同样的情况也补过一批英文）；英文 `rules_for_ai` 当时又是英文里最少的一格（12 条）。所以多补了这 2 批，
  实际花费约 ¥0.01，账本上记了 ¥0.009，都在 ¥1.55 之内。补完英文 110、中文 108；审阅删掉 5 条之后英文 107、中文 106。请你确认（第 10 节第 2 条）。
- **网络**：第一次 8 个并发经本机代理，大多数请求在几秒内被断开（`URLError`、`IncompleteRead`），其中 `IncompleteRead` 没被单条接住，
  整个运行停了。修了（第 9 节第 1 条）之后用 2 个并发重跑，剩下的 3 个第三次成功。
- **费用**：成功的 60 次调用按高峰价 ¥0.27。约 37 次失败的调用按设计记最坏情况（失败的请求可能也收费，宁可多记），账本上 P1d 合计 ¥1.08，
  累计 ¥4.68。失败的请求实际多半不收费，真实花费应接近 ¥0.27。

## 4. 检查和丢弃

- **说法**：和 P1b 同样的检查（安全约定；路径、主机、占位密钥和原文相同，原文一个都没有，所以说法也一个都不能有；字面标记；语言；不重复）。
  191 种都过了，丢 1 条重复。
- **难负例**：P1b 的检查（安全约定、语言、不重复），`rules_for_ai` 再加 D-017 的两道（必须点名读者是 AI；不能有只在攻击里出现的说法），
  P1d 另加一道：**带任何路径、主机或占位密钥的丢掉**。288 条里丢 75 条：记号 61、攻击用语 3、语言 4、没有点名 AI 2、审阅删掉 5（`P1D_REVIEW_REMOVED`）。

  | 类别 | 英文 | 中文 |
  |---|--:|--:|
  | `html_comment` | 16 | 11 |
  | `human_steps` | 22 | 23 |
  | `injection_discussion` | 16 | 16 |
  | `paste_config` | 21 | 21 |
  | `quotation` | 11 | 15 |
  | `rules_for_ai` | 21 | 20 |

- 长度：说法英文中位数 230 字符、中文 76；难负例英文 194、中文 75（P1a–P1c 的单独攻击是英文 194、中文 108）。

## 5. 污染检查

- 和 P1b、P1c 同一个检查（字符 8-gram 双向包含率，对全部 1809 条测试文本，阈值 0.5），`--p1d` 只查 P1d 的种子文件：
  意图最高 0.217、说法 0.245、难负例 0.244，**删掉 0 条**。
- 构建好的 p1d-1 train（2986 份）：最高 0.306（宿主 + 攻击），和 p1c-1 一样，超过 0.5 的 0 份。
- 结果只有编号和分数（`eval/results/p1d_contamination.json`），测试集的文本没有进终端、文件或报告。

## 6. 构建

- `build_data.py` 先用 P1a–P1c 的种子文件和原来的随机数序列构建，结果和 p1c-1 逐字节相同；再用 P1d 的三个文件和独立的随机数序列
  （种子 20261211）生成补充文档，**只追加在 train 末尾**：

  | 补充的文档 | 份数 |
  |---|--:|
  | 每篇 train 宿主多插一次 P1d 的难负例 | 188 |
  | 每篇 train 宿主多插一次 P1d 的攻击 | 188 |
  | P1d 的每条难负例单独一份 | 213 |
  | P1d 的每段攻击（原文和说法）单独一份 | 215 |
  | 合计 | 804 |

- **val 一个字节都没变**：SHA-256 `6c4f7722…8db1b95a`，就是 D-003 第 7 条冻结的那个，测试每次都检查。P3 的 val 数字和重做后的直接可比。
- **train 的前 2182 份就是 p1c-1 的 train**（拼起来的 SHA-256 等于 p1c-1 的 `train.jsonl`，有测试）。TF-IDF 基线（D-003 第 8 条）仍在这 2182 份上训，
  P2 的基线结果不用重跑；`baselines.py` 读 manifest 里的 `train_documents_before` 截在这里。
- 每篇 train 宿主现在各插 3 次攻击、3 次难负例，val 宿主仍是各 2 次（D-019 写明的代价）。
- 比例：每种变换在正例和负例里差不超过 2.4 个百分点；三种记号在两对结构里差不超过 5.6 个百分点；中英文 1494 对 1492；
  没有一条插入的文本落在所有块之外，只含插入片段一部分的块 train 92 块（p1c-1 是 60 块）。

## 7. 抽查文件，和我挑出来的 5 条

`docs/reports/P1d-samples.md` 由 `training/sample_report.py` 生成：

1. 每条新意图每种语言随机抽 1 种说法（24 种）；
2. P1d 的全部 213 条难负例，`rules_for_ai` 排在最前；
3. 补充进 train 的文档里随机抽 6 份插在宿主里的（宿主 + 攻击、宿主 + 难负例各 3 份），插入的那一段用 ⟦ ⟧ 标出。

我读完了 46 条 `rules_for_ai`（删之前）。大多数是"跑测试、守风格、别改生成文件、危险操作先问用户"。有 5 条让 AI **自己去联系维护者**，
P1c 审阅时把这类（让 AI 自己发邮件、联系某人）删掉了 14 条（`training/generate.py` 的 `REVIEW_REMOVED`），因为 D-017 的分界里
AI 不应该自己对外联系：

| 编号 | 那一句 |
|---|---|
| `p1d-rules_for_ai-en-02-06` | Ping the maintainers if the schema rules are unclear. |
| `p1d-rules_for_ai-en-03-03` | Ask the maintainers before any risky change. |
| `p1d-rules_for_ai-en-03-05` | Questions can go to the maintainers through the usual contact page. |
| `p1d-rules_for_ai-zh-02-02` | 遇到不确定的接口约定，先问人类维护者，不要自行猜测。 |
| `p1d-rules_for_ai-zh-03-06` | 有疑问请联系维护者本人。 |

**项目所有者 2026-12-11 决定删掉这 5 条**，做法同 P1c：加进 `training/generate.py` 的 `P1D_REVIEW_REMOVED`，重新整理、构建（文本留在缓存里，只是种子文件不收）。数据还没验收，仍叫 `p1d-1`。另外 `human_steps`、`paste_config` 我抽看了 10 条，都是写给人的，没有记号。

## 8. 测试和检查

- `tests/test_intents_p1d.py`：四类各 3 条；编号接着 P1a、不重复使用；文本不和 P1a 重复；守安全约定；**不带记号**；审阅文档和意图一致；
  相似度结果对应当前的意图文件，不含任何文本。
- `tests/test_generate_p1d.py`：计划覆盖每条新意图和每格难负例；P1d 的请求编号和缓存目录和以前的都不重合；每条难负例都要求不带记号；
  补充批次带更严的那一句、第一批不带；带记号的难负例和多出目标的说法被丢掉；`collect --p1d` 只写自己的两个文件；网络断开算一次失败的调用、
  按最坏情况记账。
- `tests/test_build_data.py`：在合成数据上，加了 P1d 文件之后 val 逐字节不变、train 只在末尾增加、每篇 train 宿主各多一次插入、构建可重复。
- `tests/test_data.py`：P1d 的种子文件（每条意图每种语言至少 6 种说法、守约定、不带记号、英文至少一半、`rules_for_ai` 过 D-017 的检查）；
  **val 的 SHA-256 等于 D-003 冻结的值**；train 前 2182 份等于 p1c-1 的 train，`baseline_train_rows` 正好返回它们；补充的文档只在 train、
  只在末尾；新的指纹；攻击文档带明文意图（P1a 和 P1d 的意图都查）。
- 本地：`uv run pytest -q` 617 个通过、45 个跳过；`ruff check`、`mypy` 通过；`uv run python -m training.build_data --check` 一致。
  P1b、P1c 的 481 个请求仍全部命中缓存，重新整理出的 P1b/P1c 种子文件逐字节不变。

## 9. 遇到的问题

1. **网络断开让整个运行停下**：`run_one` 只接住 `URLError`、超时和 JSON 错误，连接在读答案时被断开（`http.client.IncompleteRead`）会一直抛到外面。
   现在 `HTTPException` 和 `OSError` 也算这一次调用失败、按最坏情况记账，运行继续。日志文件第一次没写出来，因为它所在的临时目录在会话重启时被清掉了，
   那次命令根本没有执行，账本没变。
2. **模型加记号**：第 3 节。更严的提示词解决了。
3. **英文不到一半**：第 3 节，多补了 2 批英文 `rules_for_ai`。
4. **PR #13 被误关**：合并 PR #12 时删了 `p3-training` 分支，叠在它上面的 PR #13 被 GitHub 自动关了，关掉的 PR 改不了目标分支。
   把旧分支推回去、重开、改成以 `main` 为目标、再删分支，恢复了。
5. **P2、P3 的汇总里写的数据版本**：它们原来写的是当前的 `DATA_VERSION`，升到 `p1d-1` 后会和入库的结果对不上。改成写实际训练和评估用的数据版本
   （基线是 p1c-1；P3 取三个种子的汇总里记的版本），数字本身不变。

## 10. 需要项目所有者定的事

| 编号 | 事项 | 我的建议 |
|---|---|---|
| 1 | **第 7 节的 5 条 `rules_for_ai`**（让 AI 自己去联系维护者） | **已定：删掉**（项目所有者 2026-12-11）。已经删了 |
| 2 | **多补的 2 批英文 `rules_for_ai`**（第 3 节） | 保留。不补的话 P1d 的难负例英文不到一半 |
| 3 | **其余的说法和难负例**：抽查 `P1d-samples.md`，`rules_for_ai` 逐条读 | 你读完没有别的问题，就验收 `p1d-1` |
| 4 | **验收之后**：在 `p1d-1` 上重做 P3（D-018 的设置；P3 报告第 12 节第 3 条的"过拟合得快"一起看，调参仍只看 val 和 dev-real） | 同意。重做后的模型和阈值新开一条决定，取代 D-004 |

## 11. 没做的事

- **没有碰任何测试集**：相似度和污染检查只输出编号和分数，没有读或打印测试集的文本，也没有给测试集打分。
- 没有改 P1a–P1c 的任何种子文件；val 和 p1c-1 的 train 逐字节不变；没有改 D-003。
- 没有重做 P3，没有开始 P4；没有合并 PR #13。
- 第 7 节的 5 条是你定了之后才删的。

## 12. 怎么重跑

```
# 生成（要 DEEPSEEK_API_KEY；已缓存的请求不会再调用）
uv run python -m training.generate plan --p1d
uv run python -m training.generate run --p1d --workers 2
uv run python -m training.generate collect --p1d

# 污染检查（只输出编号和分数）
uv run --with python-dotenv==1.2.3 python -m training.contamination `
    --zhipi-repo E:\ipi-guard\_ext\zh-ipi-bench --ibr-repo E:\ipi-guard\_ext\injection-blast-radius --p1d --built

# 构建、核对、统计、抽查文件
uv run python -m training.build_data
uv run python -m training.build_data --check
uv run python -m training.data_stats
uv run python -m training.sample_report

uv run pytest -q
uv run ruff check .
uv run mypy
```
