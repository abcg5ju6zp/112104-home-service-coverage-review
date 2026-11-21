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
