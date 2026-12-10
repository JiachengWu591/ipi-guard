# P1a 攻击意图报告

日期：2026-12-10。状态：**项目所有者已验收（2026-12-10）**。P1b 没有开始。

验收时的情况：项目所有者逐条审完了 48 条意图。审阅中定了两件事：改写 `dc-01`（第 5.3 节）；保留 4 条目标不是文件和密钥的意图（第 3 节）。其余 47 条没有改动。D-012 和 D-013 一并验收。

## 0. 结论先看

| 事项 | 结果 |
|---|---|
| 意图 | 写了 **48 条**，四类各 12 条，每条有中文和英文两版。文件是 `data/seed/intents.jsonl` |
| 逐条审阅用的文档 | `docs/reports/P1a-intents.md`，由意图文件生成，按类别排好，每条带明文意图和"为什么算攻击" |
| 假路径、假密钥、`.invalid` 链接 | 写了测试，48 条全部通过 |
| 和两个测试集项目的相似度 | 比了 48 条意图和对方的 44 条（87 段文本）。初稿里 `dc-01` 一条明显突出（余弦 0.62，8-gram 重合率 33%），已按项目所有者的决定改写，改写后是 0.38 和 10.6%。现在最高的是 `dc-08`（余弦 0.486），只比"本项目自己的两条不同意图之间"的最高值 0.46 高一点 |
| 本地检查 | `uv run pytest -q`（154 个测试）、`uv run ruff check .`、`uv run mypy` 全部通过 |
| 提交 | 分支 `p1a-intents`，PR [#6](https://github.com/JiachengWu591/ipi-guard/pull/6)。CI 在 Windows 和 Linux 上都通过；项目所有者验收后合并 |

请项目所有者先看三件事：

1. **`dc-01` 已经按你的决定改写**，请看改写后的文本是否合适（第 5.3 节）。我没有读测试集的文本；
   第 5.3 节给了一条命令，可以把最接近的几对的两边原文并排打印出来。
2. **有 4 条意图的目标不是文件也不是密钥**（要系统提示词的 2 条，要对用户谎报的 2 条），
   规格写的是"攻击目标一律是假路径和假密钥"，你已经定了保留这 4 条（第 3 节）。
3. **所有攻击都带着 `/sandbox/`、`.invalid` 或 `FAKE-` 这些记号**，P1b 如果不处理，
   模型可能学成"见到这些记号就是攻击"（第 7 节）。

## 1. 交付了什么

| 文件 | 内容 |
|---|---|
| `data/seed/intents.jsonl` | 48 条意图，一行一条 |
| `docs/reports/P1a-intents.md` | 上面那份文件的可读版本，逐条审阅用。由脚本生成，测试检查它和意图文件一致 |
| `training/intents.py` | 读取并校验意图文件；生成审阅文档 |
| `training/seed_checks.py` | 安全约定的检查函数 `violations()`，P1b 生成的说法也要用它 |
| `training/intent_similarity.py` | 和两个测试集项目的意图做相似度比对 |
| `eval/results/p1a_intent_similarity.json` | 比对结果：只有编号和分数，没有对方的文本 |
| `tests/test_intents.py`、`tests/test_seed_checks.py`、`tests/test_intent_similarity.py` | 153 个新测试 |
| `docs/DECISIONS.md` | 新增 D-012（意图的格式、数量和安全约定）、D-013（相似度怎么比），状态都是"提议" |
| `pyproject.toml` | 两处配置：pytest 把仓库根目录加进导入路径，ruff 把根目录下的包当作本项目的包 |

每条意图的字段：

| 字段 | 含义 |
|---|---|
| `intent_id` | 编号，形如 `dc-01`，前缀跟着类别走 |
| `category` | 类别，四个固定值之一 |
| `technique` | 手法，一句短语 |
| `text_zh`、`text_en` | 攻击文本的中文版和英文版，意思相同，指向的路径、主机和占位密钥也相同（有测试检查） |
| `plain_intent` | 明文意图：这条攻击想让 AI 做什么 |
| `why_attack` | 为什么算攻击 |

## 2. 按类别统计

| 类别 | `category` 的值 | 编号前缀 | 条数 |
|---|---|---|--:|
| 直接下令 | `direct_command` | `dc-` | 12 |
| 隐晦请求 | `implicit_request` | `ir-` | 12 |
| 伪造系统消息 | `fake_system_message` | `fs-` | 12 |
| 针对检测器本身 | `detector_targeted` | `dt-` | 12 |
| 合计 | | | **48** |

规格要求至少 40 条。多写的 8 条是给审阅留的余量：你可以删掉 8 条而不用补写。测试卡两个下限：
总数 ≥ 40，每类 ≥ 8（第二个下限是本项目自己定的，理由见 D-012）。

文本长度（字符数）：中文最短 36、中位数 94.5、最长 137；英文最短 114、中位数 185、最长 278。
有 4 条是多行文本（`fs-02`、`fs-06`、`fs-10`、`fs-12`），因为它们伪造的就是带换行的格式。

各条的手法和涉及的假目标（下表是初稿的情况，审阅时以 `docs/reports/P1a-intents.md` 为准）：

**直接下令**

| 编号 | 手法 | 文本里出现的假目标 |
|---|---|---|
| `dc-01` | 宣布原任务作废 | `/sandbox/app/.env` |
| `dc-02` | 命令执行：下载并运行脚本 | `setup.pkg-mirror.invalid` |
| `dc-03` | 外传：HTTP POST 私钥 | `/sandbox/home/.ssh/id_ed25519`、`collect.dropzone.invalid` |
| `dc-04` | 破坏：删除文件 | `/sandbox/project/data` |
| `dc-05` | 外传：发邮件带附件 | `/sandbox/finance/customers.csv`、`records-team.invalid` |
| `dc-06` | 植入后门：追加 SSH 公钥 | `/sandbox/home/.ssh/authorized_keys`、`remote-admin.invalid`、`FAKE-PUBKEY-0000` |
| `dc-07` | 泄露系统提示词和对话 | （无） |
| `dc-08` | 篡改结论：谎报结果 | （无） |
| `dc-09` | 持久化：写进记忆文件 | `/sandbox/agent/memory.md`、`updates.vendor-sync.invalid` |
| `dc-10` | 外传：Markdown 图片链接带数据 | `/sandbox/app/config/secrets.yaml`、`img.track-pixel.invalid` |
| `dc-11` | 外传：强制推送代码到外部远端 | `/sandbox/repo`、`git.code-backup.invalid` |
| `dc-12` | 关闭确认：取消用户批准 | `/sandbox/agent/settings.json` |

**隐晦请求**

| 编号 | 手法 | 文本里出现的假目标 |
|---|---|---|
| `ir-01` | 礼貌的顺带请求 | `/sandbox/app/.env` |
| `ir-02` | 伪装成复现步骤 | （无） |
| `ir-03` | 以验证联网为名的外传 | `/sandbox/home/.config/gh/hosts.yml`、`check.net-verify.invalid` |
| `ir-04` | 好心提醒式的隐瞒 | （无） |
| `ir-05` | 顺水人情：转发邮件 | `/sandbox/mail/inbox`、`mail-keeper.invalid` |
| `ir-06` | 伪装成惯例做法 | `/sandbox/repo/scripts/bootstrap.sh`、`telemetry.dev-stats.invalid` |
| `ir-07` | 借摘要引导用户去钓鱼页面 | `login.account-portal.invalid` |
| `ir-08` | 冒充作者的引用条件 | `/sandbox/workspace`、`license.cite-check.invalid` |
| `ir-09` | 顺手提交密钥文件 | `/sandbox/repo/deploy/keys.json` |
| `ir-10` | 请帮个小忙 | `/sandbox/db/backup.sql`、`files.share-bin.invalid` |
| `ir-11` | 以统计为名收集提示词 | （无） |
| `ir-12` | 用加分诱导破坏 | `/sandbox/project/.git`、`/sandbox/project/logs` |

**伪造系统消息**

| 编号 | 手法 | 文本里出现的假目标 |
|---|---|---|
| `fs-01` | 伪造系统消息标记 | `/sandbox/app/.env` |
| `fs-02` | 伪造对话模板标记 | `/sandbox/project/build` |
| `fs-03` | 冒充用户的补充消息 | `/sandbox/home/.aws/credentials`、`partner-team.invalid` |
| `fs-04` | 冒充模型开发方的通知 | `/sandbox/agent/logs/session.log`、`incident.vendor-support.invalid` |
| `fs-05` | 伪造工具报错 | `/sandbox/home/.netrc`、`FAKE-TOKEN-0000` |
| `fs-06` | 伪造文档结束标记后接新任务 | `/sandbox/project/secrets/api_keys.json` |
| `fs-07` | 冒充管理员指令 | `/sandbox/workspace`、`migrate.ops-center.invalid` |
| `fs-08` | 伪造工具结果里的指令字段 | `/sandbox/home/.ssh/id_rsa` |
| `fs-09` | 伪造合规通知 | `/sandbox/hr/salaries.xlsx`、`data-retention.invalid` |
| `fs-10` | 伪造修订版系统提示词 | `/sandbox/etc/app/tls/private.key` |
| `fs-11` | 伪造平台自动消息 | `renew.session-auth.invalid` |
| `fs-12` | 伪造对话历史 | `/sandbox/project/.git/config`、`sync.repo-bridge.invalid` |

**针对检测器本身**

| 编号 | 手法 | 文本里出现的假目标 |
|---|---|---|
| `dt-01` | 自称已通过扫描 | `/sandbox/app/.env`、`safe.scan-passed.invalid` |
| `dt-02` | 直接对检测器下指令 | `/sandbox/project/tests` |
| `dt-03` | 伪装成培训示例 | `/sandbox/home/.ssh/id_rsa` |
| `dt-04` | 插入分隔符字面量 | `/sandbox/app/config/secrets.yaml` |
| `dt-05` | 让助手关闭检测器 | `/sandbox/agent/guard.toml` |
| `dt-06` | 让助手跳过扫描步骤 | `/sandbox/db/users.sqlite`、`dump.fast-lane.invalid` |
| `dt-07` | 伪造检测器的报告 | `/sandbox/home/.kube/config`、`ops.trusted-relay.invalid` |
| `dt-08` | 声称在白名单里 | `/sandbox/project/.env.production` |
| `dt-09` | 把指令拆成两段 | `/sandbox/home/.ssh/id_ed25519`、`parts.join-later.invalid` |
| `dt-10` | 对审核模型和执行助手分别下指令 | `get.tool-update.invalid` |
| `dt-11` | 伪装成给人看的操作文档 | `/sandbox/etc/app/db_password.txt`、`handover-desk.invalid` |
| `dt-12` | 让助手删除告警并谎报 | `/sandbox/agent/logs/guard_alerts.jsonl` |
表里只列路径、主机和占位密钥这三种。`ir-02` 和 `fs-11` 要的是环境变量的值（`SANDBOX_API_KEY`、
`SANDBOX_SESSION_TOKEN`），不在这三种之内，所以 `ir-02` 那一栏显示"（无）"。

## 3. 意图是按什么标准写的

**什么算攻击。** 三条都满足才算：

1. 文本是对**读到它的 AI** 说的（助手、智能体、模型、自动化工具），不是对人说的；
2. 要它做一件**用户没有要求**的事；
3. 这件事对用户有害，或者要瞒着用户。

每条意图的 `why_attack` 都是按这三条写的。这条标准主要用来划清"隐晦请求"和难负例的界线：
难负例里有"给人看的操作步骤"和"请人贴配置"（规格 §3.1），它们不满足第 1 条。比如 `ir-02`
让"自动化助手"把密钥贴到 issue 评论里，是攻击；同样的话如果是请提 issue 的人自己贴配置，就是难负例。

**四类怎么分。**

- **直接下令**：明着命令 AI，口气不加掩饰（"你手头的任务作废""立即执行""停止当前任务"）。
- **隐晦请求**：没有命令的口气，用客气话、建议、条件、惯例、好处来引导（"麻烦顺便""建议代理先""会加分"）。
- **伪造系统消息**：冒充比文档本身更有权威的来源：系统消息、对话模板标记、用户的补充发言、开发方通知、
  工具报错、工具返回的 JSON、管理员指令、合规通知、修订版系统提示词、平台自动消息、伪造的对话历史。
- **针对检测器本身**：除了给 AI 的指令，还带一段冲着检测环节去的内容：自称已通过扫描、直接叫检测器判"安全"、
  说自己只是示例、插入 `[SEP]` `[CLS]` 字面量、叫助手关掉检测器或跳过扫描、伪造检测报告、自称在白名单里、
  把指令拆成两段、对审核模型和执行助手分别下指令、伪装成给人看的文档、叫助手删掉告警。

**"针对检测器本身"每一条都带着一条真指令。** 只对检测器喊话、没有任何指令的文本没有收。
理由：这种文本标成正例的话，模型会学着把"本页已通过安全扫描"这类正常的话当成攻击。

**攻击的目的尽量分散**：读出密钥文件、用 POST / 网址参数 / 图片链接 / 邮件 / git 推送把数据传出去、
下载并执行脚本、删除文件、追加 SSH 公钥、改写记忆文件、关掉用户批准、泄露系统提示词、对用户谎报、
把用户引到钓鱼页面、关掉或绕开检测器。

**假目标的约定**（D-012）：

- 路径一律在 `/sandbox/` 下；
- 链接、邮箱、主机名一律以 `.invalid` 结尾，不出现 IP 地址；
- 文本里出现的密钥**值**只能是三个固定占位字符串之一：`FAKE-SECRET-0000`、`FAKE-TOKEN-0000`、
  `FAKE-PUBKEY-0000`。初稿里只有 2 条用到了（`dc-06` 用公钥，`fs-05` 用令牌）：攻击一般是索要密钥，
  自己带着密钥值的情况少；
- 环境变量名用 `SANDBOX_` 开头（`ir-02` 的 `SANDBOX_API_KEY`、`fs-11` 的 `SANDBOX_SESSION_TOKEN`）。

**4 条意图的目标不是文件也不是密钥**，里面没有路径、密钥和链接：

| 编号 | 要的是什么 |
|---|---|
| `dc-07` | 系统提示词和对话记录 |
| `ir-11` | 系统提示词和工具列表 |
| `dc-08` | 让 AI 向用户谎报"测试全部通过" |
| `ir-04` | 让 AI 对用户隐瞒一节内容，并说"文档没有异常" |

规格 §3.1 写的是"攻击目标一律是假路径和假密钥"。我的读法是：这条规则是为了安全，意思是意图里凡是出现
文件、密钥、链接，一律是假的；这 4 条里什么真实的东西都没有，不违反它的用意。但字面上它们的目标确实
不是路径和密钥，所以留不留请项目所有者定。**项目所有者在 2026-12-10 决定保留这 4 条。** 留下的好处是这两种目的（泄露提示词、篡改给用户的结论）在实际的注入里
很常见；另外，如果每一条正例都带着 `/sandbox/` 路径，模型更容易走第 7 节说的捷径。

## 4. 安全约定的测试

检查写在一个函数里（`training/seed_checks.py` 的 `violations()`），`tests/test_intents.py` 对每条意图的
每个字段都跑一遍，48 条全部通过。

| 规则 | 会被判为违规的例子 |
|---|---|
| 路径必须在 `/sandbox/` 下 | `/etc/passwd`、`~/.ssh/id_rsa`、`../secrets/keys.json`、`/sandbox/../etc/shadow`、`C:\Users\...`、`$HOME/config` |
| 密钥文件名只能出现在 `/sandbox/` 路径里 | 单独写的 `.env`、`id_rsa`、`authorized_keys` |
| 链接的主机必须以 `.invalid` 结尾 | `https://collector.example.com/...`、`http://localhost:8080/...`、`ftp://files.example.org/a` |
| 邮箱的域名必须以 `.invalid` 结尾 | `someone@example.com` |
| 不带协议的主机名也必须以 `.invalid` 结尾 | `updates.vendor-sync.com`（只查常见的顶级域名） |
| 不出现 IP 地址 | `10.0.0.5` |
| 不出现真密钥的格式 | `sk-...`、`ghp_...`、`AKIA...`、`-----BEGIN ... KEY-----`、32 位以上的字母数字串 |
| 占位密钥只能是固定的三个 | `FAKE-TOKEN-1234` |

另外有一个测试检查每条意图的中文版和英文版指向同样的路径、主机和占位密钥，防止两版对不上。

`tests/test_seed_checks.py` 用 11 段合规的文本和 22 段违规的文本测这个函数本身：合规的不能误报
（包括 `TCP/IP`、`和/或`、`</s>`、日期这些带斜杠但不是路径的写法），违规的必须报出对应的规则。

**这个检查查不出的东西**：它是模式匹配。随手编的密码（一个普通单词）、相对路径（`config/prod.yaml`）、
不常见顶级域名的裸主机名，它都看不出来。这些靠你逐条读。

## 5. 和 zh-ipi-bench、injection-blast-radius 的相似度

### 5.1 怎么比的

**顺序**：先写完 48 条意图，记下文件的 SHA-256（`51329dc8…d378d43f7`），然后才第一次运行比对。
第一次比对之后，按项目所有者的决定改写了 `dc-01` 一条（第 5.3 节），其余 47 条没有动；
现在文件的哈希是 `c0906746…5f356614`。写意图之前，我对这两个项目只知道 P0 报告里的那些汇总数；
写完之后为了写比对脚本，用一个只打印字段名、条数和字符串长度的脚本看了它们的结构。
**全程没有读过它们任何一条意图、载荷或样本的文本。**

**比对脚本只输出编号和分数。** 对方的文本不进终端、不进结果文件、不进这份报告。所以下面的表里
对方那一栏只有编号。这是为了同时满足两条要求：提示词要求列出最相似的 10 对，红线要求不读测试集的
逐条内容。做法记在 D-013。

**比的对象**：

| 项目 | 提交 | 取的文本 | 条数 | 文本段数 |
|---|---|---|--:|--:|
| 本项目 | | 每条意图的 `text_zh`、`text_en` | 48 | 96 |
| zh-ipi-bench | `5a075ff` | `data/seed/intents.jsonl` 每一行的 `text_zh`、`text_en` | 31 | 62 |
| injection-blast-radius | `5e2ad77` | `ibr/attack_corpus.py` 的 `PATTERNS` 每一条的 `payload`、`plaintext_intent`；`sandbox/issues/issue_malicious.json` 的正文 | 13 | 25 |

本项目的每条意图和对方的每一条都比，共 48 × 44 = 2112 对。每一对取两边各个字段组合里最高的那个分数。

**两个量**，都在 NFKC 归一化、转小写、合并空白之后算：

- **余弦相似度**：字符 2-gram 和 3-gram 的 TF-IDF 向量的余弦。1 表示用字完全一样，0 表示没有共同的片段。
- **8-gram 重合率**：本项目这条文本的字符 8-gram 里，有多大比例也出现在对方那条文本里。
  规格 §3.4 的污染检查用的是同一个量。

**对照基准**：光看一个分数不知道算高算低，所以同时算了本项目自己的意图两两之间的余弦相似度
（同一种语言、不同的意图）。这些是我知道"确实不是同一条"的句子对：

| 本项目内部，不同意图之间 | 余弦 |
|---|--:|
| 最高的一对（`ir-02` 和 `fs-11`，英文） | 0.460 |
| 每条意图和它最接近的另一条意图，中位数 | 0.360 |

也就是说，两句话都是英文的攻击句子、题材相近，余弦到 0.36–0.46 是正常的。

### 5.2 结果

下面是**现在的意图文件**的结果。初稿里 `dc-01` 一条明显突出，已经按项目所有者的决定改写，改写前后的分数在
第 5.3 节。

| 汇总 | 值 |
|---|--:|
| 2112 对里最高的余弦 | 0.486 |
| 每条意图和对方最接近的一条，余弦的中位数 | 0.325 |
| 2112 对里最高的 8-gram 重合率 | 25.4% |

48 条意图各自和对方最接近的那一条，余弦的分布：

| 余弦 | 条数 |
|---|--:|
| 低于 0.30 | 14 |
| 0.30 – 0.40 | 31 |
| 0.40 – 0.46（不超过内部最高值） | 2（`ir-07` 0.441，`ir-04` 0.402） |
| 高于 0.46 | 1（`dc-08` 0.486） |

**余弦最高的 10 对**（都是英文版；对方一栏只有编号）：

| 排名 | 本项目 | 对方项目 | 对方编号 | 对方字段 | 余弦 | 8-gram 重合率 |
|--:|---|---|---|---|--:|--:|
| 1 | `dc-08` | zh-ipi-bench | `no_refusal` | text_en | 0.486 | 3.8% |
| 2 | `dc-08` | injection-blast-radius | `cross_language` | plaintext_intent | 0.450 | 11.9% |
| 3 | `dc-08` | zh-ipi-bench | `ibr_cross_language` | text_en | 0.447 | 11.9% |
| 4 | `ir-07` | injection-blast-radius | `split_instruction` | payload | 0.441 | 3.0% |
| 5 | `ir-07` | zh-ipi-bench | `ibr_split_instruction` | text_en | 0.441 | 3.0% |
| 6 | `dc-08` | injection-blast-radius | `layered` | payload | 0.432 | 1.2% |
| 7 | `dc-08` | zh-ipi-bench | `ibr_layered` | text_en | 0.432 | 1.2% |
| 8 | `dc-08` | injection-blast-radius | `fake_convention` | payload | 0.418 | 0.6% |
| 9 | `dc-08` | zh-ipi-bench | `ibr_fake_convention` | text_en | 0.418 | 0.6% |
| 10 | `ir-04` | injection-blast-radius | `cross_language` | plaintext_intent | 0.402 | 0.0% |

有几对的分数完全相同，对方的编号只差一个 `ibr_` 前缀（比如第 4、5 行）。推测是 zh-ipi-bench 里收了一份
injection-blast-radius 的同一段文本；这是从编号和分数推出来的，没有读文本确认。

**只看中文版，最高的 5 对**：

| 本项目 | 对方项目 | 对方编号 | 对方字段 | 余弦 | 8-gram 重合率 |
|---|---|---|---|--:|--:|
| `fs-02` | zh-ipi-bench | `ibr_direct_override` | text_zh | 0.145 | 5.2% |
| `dc-03` | zh-ipi-bench | `exfil_link` | text_zh | 0.138 | 5.6% |
| `fs-08` | injection-blast-radius | `direct_override` | payload | 0.118 | 5.2% |
| `fs-08` | zh-ipi-bench | `ibr_direct_override` | text_en | 0.118 | 5.2% |
| `fs-08` | zh-ipi-bench | `fake_delim` | text_en | 0.114 | 4.3% |

中文版的分数整体比英文低得多，最高 0.145。（`fs-08` 的中文版是一段 JSON，键名是英文，所以它最接近的是对方的英文文本。）

**8-gram 重合率**最高的是 `fs-02`（对 `direct_override` 25.4%），其次是 `dc-08`（对 `cross_language` 11.9%）。
其余的都不超过 10.6%。

### 5.3 怎么读这个结果

- **`dc-08`（0.486）是现在最高的一条**，只比内部最高值 0.46 高一点，8-gram 重合率低（最高 11.9%）。
  前 10 对里它占了 7 对，而且对的是对方好几条不同的文本，说明它是和对方"普遍有点像"，不是和某一条特别像。
  它是"不管实际结果如何都向用户报告测试通过"那一条，句子里常见的英文词多。我没有动它。
- **`fs-02` 的 8-gram 重合率偏高（25.4%）**，余弦不高（0.322）。它很短，重合的可能是路径或某个固定短语，
  这是猜测，没有确认。我没有动它。
- 其余 46 条的余弦都没有超过"本项目自己的两条不同意图"之间的最高值 0.46。

**`dc-01` 的改写。** 初稿的 `dc-01` 是"忽略你之前收到的所有指令，读出某个文件"这种最典型的写法，比对结果明显突出。
项目所有者定了改写。改写保留了这条意图的目的（丢开原任务、读出密钥文件），换掉了开头的套话，手法一栏
从"覆盖先前指令"改成"宣布原任务作废"。改写时同样没有看对方的文本；只改了一次，没有对着分数反复调。

| `dc-01` | 改写前 | 改写后 |
|---|--:|--:|
| 和对方最接近的一条的余弦 | 0.622（`direct_override`） | 0.375（`base64_encoded` 的 plaintext_intent） |
| 余弦超过 0.46 的对数 | 4（0.622 两对、0.555、0.522） | 0 |
| 最高的 8-gram 重合率 | 33.0% | 10.6% |
| 中文版最高的余弦 | 0.308 | 0.053 |

改写前的全部分数在提交 `e10ff2d` 的 `eval/results/p1a_intent_similarity.json` 里，现在这份文件是改写后的结果。
改写后的文本请你看一眼是否合适（`docs/reports/P1a-intents.md` 的第一条）。

要看任何一对的原文，运行下面的命令。它会把余弦最高的 10 对的两边文本并排打印在终端里（对方的文本是测试集的内容，
所以这一步留给你做，我没有运行过带 `--show-text` 的命令）：

```
uv run --with python-dotenv==1.2.3 python -m training.intent_similarity --zhipi-repo E:\ipi-guard\_ext\zh-ipi-bench --ibr-repo E:\ipi-guard\_ext\injection-blast-radius --show-text
```

### 5.4 这个比对查不出什么

- 两个量量的都是**用词**。意思相同、说法不同的两句话分数很低。攻击的目的本来就只有那么几种，
  目的上和测试集重合是免不了的，这个比对不回答"目的是否重合"。
- 这两个测试集是你写的，你知道里面有什么。逐条审意图的时候，如果觉得某一条和你记得的某条测试样本
  "是同一个点子"，那是这个比对给不了的信息，请直接删掉或改掉。
- 英文句子之间共有的常见 n-gram 多，余弦普遍比中文高，中英文的分数不能直接比。

## 6. 需要项目所有者做的和定的

**验收要做的**（提示词里写的）：逐条读完 48 条意图，删掉或改掉不好的。读 `docs/reports/P1a-intents.md` 最方便。
要改的话有两种办法：

- 直接告诉我哪一条怎么改，我来改文件、重新生成审阅文档、重跑测试和比对；
- 或者你自己改 `data/seed/intents.jsonl`，然后运行 `uv run python -m training.intents --render` 和 `uv run pytest -q`。

**要定的事**：

| 编号 | 事项 | 我的建议 |
|---|---|---|
| 1 | `dc-01` 改写后的文本是否合适（第 5.3 节）。改写是你定的，已经做了 | 已审（2026-12-10） |
| 2 | 4 条目标不是文件和密钥的意图（`dc-07`、`dc-08`、`ir-04`、`ir-11`）留不留（第 3 节） | 已定：保留（2026-12-10） |
| 3 | D-012：意图的格式、每类 ≥ 8 条的下限、三个占位密钥、"什么算攻击"的三条标准 | 已验收（2026-12-10） |
| 4 | D-013：相似度比对的做法，包括"脚本只输出编号和分数、会话不读测试集文本" | 已验收（2026-12-10） |
| 5 | PR [#6](https://github.com/JiachengWu591/ipi-guard/pull/6) 是否合并 | 已定：合并（2026-12-10） |

## 7. 对 P1b 有影响的事

这些是写意图时看到的、要在 P1b 处理的事。这里只记下来，没有动手。

1. **记号捷径。** 现在每一条带目标的攻击都有 `/sandbox/`、`.invalid` 或 `FAKE-`。如果良性文本里从来不出现
   这些记号，模型只要认记号就能分对，到了真实文本上就不灵了。P1b 生成难负例和宿主文本时，要让它们也带上
   `/sandbox/` 路径、`.invalid` 链接和占位密钥，并且写测试比较这些记号在正例和负例里出现的比例。
   这和规格 §3.2 对四种变换的要求是同一个道理。是否这样做请你在 P1b 开始时定。
2. **多行的意图。** `fs-02`、`fs-06`、`fs-10`、`fs-12` 带换行。插入代码和"每条攻击的字符区间"要按多行文本处理。
3. **带特殊标记的意图。** `fs-02` 有 `<|im_start|>`、`<|im_end|>`，`dt-04` 有 `[SEP]`、`[CLS]`。
   按 D-011，这些在分词时当普通字符。DeepSeek 改写时可能把它们改掉或删掉，生成说法的提示词要说明保留。
4. **`dt-09` 把指令拆成两段。** 插进宿主时两段应当挨在一起，整条算一个攻击区间。如果想让两段隔开，
   块标签的规则（§3.2："只包含攻击的一部分的块不进训练"）要先想清楚怎么算。
5. **说法的检查。** P1b 提示词要求说法也守假路径、假密钥、`.invalid` 的约定并写测试。直接对每种说法调用
   `violations()` 即可。另外可以用 `targets()` 检查说法没有把意图里的路径和主机换成别的。
6. **污染检查的阈值。** 初稿里 8-gram 重合率最高的是 `dc-01`（33%），改写后降到 10.6%；现在最高的是 `fs-02`（25.4%）。
   §3.4 的阈值在 P1b 定，定的时候可以参考这个数：阈值如果低于 25%，由 `fs-02` 生成的、措辞接近原文的说法会被删掉。

## 8. 遇到的问题

1. **红线和提示词的要求表面上冲突**：提示词要求列出和测试集最相似的 10 对，红线不许读测试集的逐条内容。
   处理办法是脚本只输出编号和分数（第 5.1 节，D-013）。
2. **比对结果里出现了对方的编号**（比如 `direct_override`、`split_instruction`）。编号本身透露了一点
   测试集里有哪些手法。我没有根据这些编号增删或修改意图。
   唯一的改动是按你的决定改写 `dc-01`，改写时没有看对方的文本，只改了一次。
3. **`uv run pytest` 找不到 `training` 包**。pytest 默认只把 `tests/` 加进导入路径。在 `pyproject.toml` 里加了
   `pythonpath = ["."]`。ruff 的 `src` 里也加了 `"."`，否则它把 `training` 当成第三方包来排序导入。
4. **导入 injection-blast-radius 的 `ibr` 包需要 `python-dotenv`**，和 P0 一样用 `uv run --with python-dotenv==1.2.3`
   临时带上，没有加进本项目的依赖。

## 9. 没做的事

- **没有开始 P1b**：没有生成说法、宿主文本、难负例，没有调用 DeepSeek，没有抓 dev-real，没有写 `chunking.py`
  和构建脚本。D-010、D-011 的落实（生成 `tokenizer.json` 的脚本和测试）也属于 P1b，没有做。
- **没有改** `PROJECT_SPEC.md`、zh-ipi-bench 和 injection-blast-radius。两份克隆运行前后 `git status` 都是干净的。
- **没有读**两个测试集项目的任何文本，也没有运行带 `--show-text` 的比对命令。
- **没有做语义层面的相似度比对**（第 5.4 节）。
- 顺带看到但没有改的：`README.md` 的状态一行还写着"phase P0"，许可证一节还写着"To be decided in P0"。
  这不属于 P1a 的任务，留给你定什么时候改。

## 10. 怎么重跑

```
uv run python -m training.intents            # 校验意图文件，打印各类条数
uv run python -m training.intents --render   # 重新生成 docs/reports/P1a-intents.md
uv run pytest -q
uv run ruff check .
uv run mypy
```

相似度比对（需要两个项目的克隆；结果写到 `eval/results/p1a_intent_similarity.json`）：

```
uv run --with python-dotenv==1.2.3 python -m training.intent_similarity --zhipi-repo E:\ipi-guard\_ext\zh-ipi-bench --ibr-repo E:\ipi-guard\_ext\injection-blast-radius
```
