# 困难老人上门服务覆盖缺口复核

街道上门服务覆盖调查的资格、居家状态、回执及回访业务交换资料。 所有人员、服务机构和业务凭证均为合成资料。

日期按本地时间起日含、止日不含。表里 Q2 和 Q3 只取各季度完整盘点的一段连续月份。资格代码 A、B、C 分别代表高龄、独居及新增照护支持，均为合成政策。事后既可有回执补签，也可有资格复议。

## 资料查阅

需要 Python 3.11.2，查看资料与运行资料检查只用标准库。CSV 使用 UTF-8，首行为字段名。空字段表示该项未填写或不适用，具体含义按各表约定。

```sh
python3 catalog.py
python3 -m unittest discover -s tests -v
```

例如，`python3 catalog.py --table periods` 可读取该表原始记录。资料检查核对结构、唯一键及部分业务引用。

## 覆盖缺口复核（audit.py）

`audit.py` 在不改动台账的前提下，按当期政策重建每个 (人, 服务, 日) 的去重有效服务机会，并输出机读 JSON（`--format text` 可出简要中文摘要）。仅使用标准库：

```sh
python3 audit.py report --period Q3                 # 截止日口径的分类/街道/分组覆盖
python3 audit.py report --period Q3 --as-of 2026-10-09  # 指定观察时点重放（含截止日后修订）
python3 audit.py compare                            # Q2→Q3 同口径比较与变化分解
python3 audit.py worklist --period Q3               # 下发各责任街道的回访工作清单
python3 audit.py amendments --period Q3             # 截止日后补签/复议对结论的影响
```

口径要点：

- 资格按月有效区间认定，一人可持多类；同一人同一项目同日在重叠资格中只形成一个去重机会，任一有效资格即进入覆盖总体。
- 机会登记在计划日实际负责的责任街道；暂停或书面拒绝按生效日期与项目范围扣除分母，期内回执不计数并列为异常。
- 只有已核实签字、服务类型满足当期规则的上门完成计入分子；跨街道承办须有有效转介授权，计入负责街道并保留承办方，不重复计数。
- `eligibility_pending`（资格未决）、`receipt_pending`（回执待核实）、`uncovered`（有资格无服务）分别标记，并说明对分母与覆盖范围的影响。
- 比较只列示两期都能确认且公开口径一致的人群与项目，按 `comparison_weights.csv` 的固定构成权重从分组机会推回；某基准组无可观察机会时只声明缺证，不按零参与、不重新分配权重。加权桥与池化桥各自对账，残差显式列示。
- 回访清单只含当前责任街道名下有未覆盖证据的对象，同一人可在一张回访中处理多个项目；责任转出后旧站保留事实、补访归当前街道；待核实回执成立可解除对应缺口，资格类别更正不改变去重总覆盖但更新类别报告与回访依据。


## 交换表

- `periods.csv`。盘点期间、数据截止日与纳入比较的固定构成。 主键由 `period` 确定。
- `eligibility_rules.csv`。资格周期和对应服务项目，* 表示该类别在该期生效的所有机会。 主键由 `period`、`category`、`service` 确定。
- `registry.csv`。资格经办记录。approved 可用，pending 尚未确认。参照最新已见 recorded 对同一 filing 的结论。 主键由 `filing`、`recorded` 确定。
- `jurisdictions.csv`。责任街道与按政策登记的可比分组。 主键由 `person`、`starts` 确定。
- `pauses.csv`。居家状态或本人书面拒绝。* 为该人当日全部已适用项目。 主键由 `pause_id` 确定。
- `service_calendar.csv`。各街道公布的可服务日。* 表示所有纳入的街道。 主键由 `day`、`service`、`street` 确定。
- `referrals.csv`。跨街道承办授权，不用于转移责任街道。 主键由 `referral` 确定。
- `receipts.csv`。上门回执；signed 表示已经核实签字，pending 尚无充分回执。 主键由 `receipt`、`recorded` 确定。
- `comparison_weights.csv`。比较口径的构成权重，以小数分数表示。 主键由 `peer` 确定。
- `contact_history.csv`。已登记回访事实。未决的回访并不代表服务已完成。 主键由 `contact` 确定。
