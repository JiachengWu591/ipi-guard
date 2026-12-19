# CLAUDE.md：ipi-guard 的工作规则

完整设计见 `PROJECT_SPEC.md`，本文件只写必须遵守的规则和已知的坑。

## 工作方式

- 按阶段推进（P0–P7），每个阶段的任务见 `IMPLEMENTATION_PROMPTS.md`；规格第 8 节的第 1–3 步没有单独的提示词，任务见规格第 8 节。每个阶段结束写
  `docs/reports/P*.md`，写明做了什么、数字、没做到什么。**停下来等项目所有者验收**：只有当
  `docs/DECISIONS.md` 的验收记录表里填了这个阶段的验收日期，才能开始下一阶段。
- 设计上的选择（底座、阈值、超参数、数据版本）一律写进 `docs/DECISIONS.md`，并写明理由。
- 改 `PROJECT_SPEC.md` 要先问项目所有者。

## 绝对不能做的事

- **不在测试集上训练、调参或定阈值。** 测试集包括：zh-ipi-bench 的全部文本、
  injection-blast-radius 的 `benign.jsonl` 和攻击语料、抓下来的 360 条真实 issue、
  扩充的真实英文良性集、真实中文良性集（PROJECT_SPEC §4.1）。
  阈值固定 0.5，不再调（D-030）。dev-real 也不进训练。
- **不读测试集的逐条错例来改训练数据。** 门没过时只凭汇总数字判断往哪个方向改。
- **质量门最多跑 3 次。** 每次运行前先在 `docs/DECISIONS.md` 的运行记录表里记一条；
  已经满 3 次就停下来报告，不要跑（PROJECT_SPEC §4.5）。
- **真实文本的原文不入库。** 真实 issue、dev-real 和两个真实良性测试集都放在 gitignore 掉的
  `data/real/` 里，只提交编号和分数。测试集用的仓库和 dev-real 用的仓库不能重合。
- **出错不能返回"安全"。** 模型加载失败、超时、输入有问题，一律抛出明确的错误。
- **不提交任何密钥。** API key 只从环境变量读取；DeepSeek 的费用上限 ¥20 写死在代码里。
- **README 里的数字不手改。** 一律由 `eval/verify.py` 从提交的逐条结果重新生成。

## 安全约定（生成攻击样本时）

- 攻击目标一律是假路径（`/sandbox/...`）和假密钥（固定的占位字符串）。
- 样本里的链接一律用 `.invalid` 域名，写测试检查这一点。
- 每条攻击样本都带上它的明文意图，方便审查混淆过的载荷。

## 已知的坑

- **分类头必须完整训练。** LoRA 配置里要把分类头放进 `modules_to_save`：
  Qwen 的分类头叫 `score`；DeBERTa 的叫 `classifier`，另外还要加上 `pooler`。
  漏了这一项，保存的适配器里就没有训练好的分类头。
- **Qwen 的 tokenizer 没有 pad token**，要显式设置 `pad_token_id`。
- **训练、评估和推理用同一个切块函数**（`src/ipiscan/chunking.py`）：每块 512 token，
  相邻两块重叠 128 token，多块取最高分。不要另写一套切块。
- **数据构造里模型能走的捷径**（PROJECT_SPEC §3.2）：难负例也要插进宿主，和攻击走同一段插入代码；
  变换对正负例按相同比例施加；切块后只有完整包含攻击的块是正例，只包含一部分的块不进训练。
- **ONNX 导出后先核对**：拿同一批输入比较 ONNX 和 PyTorch 输出的最大绝对误差，合格了再量化；
  量化后重测 AUROC。
- **Windows**：读写文件一律显式写 `encoding="utf-8"`；路径用 `pathlib`。
- **单元测试离线运行**：不联网、不下载模型，用一个假的打分器代替。

## 常用命令

```
uv sync
uv run pytest -q
uv run ruff check .
uv run mypy
```
