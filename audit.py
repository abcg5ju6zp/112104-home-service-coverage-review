"""困难老人上门服务覆盖缺口复核引擎。

按当期政策重建每个 (人, 服务, 日) 的有效服务机会：
- 资格按本地政策按月有效区间认定，一人可同时持有多类，任一有效资格即进入覆盖总体；
- 同一人同一项目同日在重叠资格中只形成一个去重机会；
- 机会登记在计划日实际负有责任的街道，暂停/书面拒绝按生效日期与项目范围扣除；
- 只有已核实签字且服务类型满足当期规则的上门完成才计入分子；
- 跨街道服务凭转介授权计入负责街道，承办方保留，转出/转入不重复计数；
- 资格未决、回执待核实、有资格无服务分别标记，并说明对分母与覆盖范围的影响。

比较口径只列示两期都能确认且公开口径一致的人群与项目，使用计划给定的构成权重，
从分组机会推回可比结果；某基准组无可观察机会时只声明缺证，不按零参与、不换权重。

所有日期按本地时间起含、止不含处理。仅使用标准库。
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Iterable

DATA = Path(__file__).resolve().parent / "data"


# ---------------------------------------------------------------------------
# 资料读取与小工具
# ---------------------------------------------------------------------------

def _parse_day(value: str) -> date:
    return date.fromisoformat(value)


def _iso(day: date) -> str:
    return day.isoformat()


def _daterange(start: date, end: date):
    """起含止不含地遍历日期。"""
    day = start
    while day < end:
        yield day
        day += timedelta(days=1)


def _clamp(start: date, end: date, window_start: date, window_end: date):
    """把 [start, end) 裁剪进观察窗口，返回 None 表示无交集。"""
    lo = max(start, window_start)
    hi = min(end, window_end)
    return (lo, hi) if lo < hi else None


def read_table(name: str):
    """读取一张已登记的原始交换表（空字段保留为空字符串）。"""
    with (DATA / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        yield from csv.DictReader(handle)


def _load_rows():
    return {
        name: list(read_table(name))
        for name in (
            "periods", "eligibility_rules", "registry", "jurisdictions",
            "pauses", "service_calendar", "referrals", "receipts",
            "comparison_weights", "contact_history",
        )
    }


def _latest_by_key(rows, key_fields, order_field="recorded"):
    """同一主键只保留时间戳最新的一条（台账要求参照最新已见结论）。"""
    latest: dict[tuple, dict] = {}
    for row in rows:
        key = tuple(row[f] for f in key_fields)
        if key not in latest or row[order_field] >= latest[key][order_field]:
            latest[key] = row
    return list(latest.values())


def _all_versions(rows, key_fields):
    grouped: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[tuple(row[f] for f in key_fields)].append(row)
    return grouped


# ---------------------------------------------------------------------------
# 领域对象
# ---------------------------------------------------------------------------

@dataclass
class Opportunity:
    """一个去重后的有效服务机会（同一人同一项目同日只有一个）。"""
    person: str
    service: str
    day: str
    owner: str
    peer: str
    categories: list[str]
    paused: bool
    pause_ids: list[str]
    eligibility_pending: bool
    pending_filings: list[str]
    receipt_id: str | None
    receipt_status: str | None
    provider: str | None
    referral: str | None
    covered: bool
    gap_flag: str | None
    gap_reason: str | None

    def key(self) -> tuple[str, str, str]:
        return (self.person, self.service, self.day)

    def to_dict(self) -> dict:
        return {
            "person": self.person, "service": self.service, "day": self.day,
            "owner": self.owner, "peer": self.peer,
            "categories": sorted(self.categories),
            "paused": self.paused, "pause_ids": self.pause_ids,
            "eligibility_pending": self.eligibility_pending,
            "pending_filings": self.pending_filings,
            "receipt_id": self.receipt_id, "receipt_status": self.receipt_status,
            "provider": self.provider, "referral": self.referral,
            "covered": self.covered,
            "gap_flag": self.gap_flag, "gap_reason": self.gap_reason,
        }


@dataclass
class _Rate:
    covered: int
    total: int

    @property
    def rate(self) -> float | None:
        return None if self.total == 0 else self.covered / self.total

    def to_dict(self) -> dict:
        return {"covered": self.covered, "opportunities": self.total,
                "coverage": None if self.rate is None else round(self.rate, 6)}


@dataclass
class _Snapshot:
    period: str
    as_of: str
    window: tuple[date, date]
    opportunities: list[Opportunity]
    receipts_used: set
    exceptions: list[dict]
    contacts: list[dict]
    peers: list[str]
    weights: dict[str, float]


# ---------------------------------------------------------------------------
# 快照重建：在某个观察时点（默认数据截止日）重放台账
# ---------------------------------------------------------------------------

def build_snapshot(period: str, rows: dict, as_of: str | None = None) -> _Snapshot:
    period_row = next(r for r in rows["periods"] if r["period"] == period)
    window = (_parse_day(period_row["from"]), _parse_day(period_row["to"]))
    cutoff = _parse_day(period_row["cutoff"])
    as_of_day = _parse_day(as_of) if as_of else cutoff

    # 当期规则：类别 -> 服务集合；* 展开为该期全部服务
    rules = [r for r in rows["eligibility_rules"] if r["period"] == period]
    all_services = sorted({r["service"] for r in rules})
    category_services: dict[str, set[str]] = defaultdict(set)
    for row in rules:
        if row["service"] == "*":
            category_services[row["category"]].update(all_services)
        else:
            category_services[row["category"]].add(row["service"])

    # 资格结论：同一 filing 只取 as_of 当天可见的最新一条
    registry_versions = _all_versions(rows["registry"], ["filing"])
    approved: list[dict] = []
    pending: list[dict] = []
    for versions in registry_versions.values():
        visible = [v for v in versions if _parse_day(v["recorded"]) <= as_of_day]
        if not visible:
            continue
        visible.sort(key=lambda v: v["recorded"])
        latest = visible[-1]
        if latest["status"] == "approved":
            approved.append(latest)
        elif latest["status"] == "pending":
            pending.append(latest)

    def filings_in_force(person, day):
        """返回该人该日在期内有效的 (filing, category, status) 清单。"""
        active = []
        for row in approved + pending:
            if row["person"] != person:
                continue
            starts, ends = _parse_day(row["starts"]), _parse_day(row["ends"])
            if starts <= day < ends and window[0] <= day < window[1]:
                active.append(row)
        return active

    # 责任街道分段（按 person 组织，二分规模小直接扫描）
    juris_by_person: dict[str, list[dict]] = defaultdict(list)
    for row in rows["jurisdictions"]:
        juris_by_person[row["person"]].append(row)

    def owner_at(person, day):
        for row in juris_by_person.get(person, ()):
            if _parse_day(row["starts"]) <= day < _parse_day(row["ends"]):
                return row["street"], row["peer"]
        return None, None

    # 暂停 / 书面拒绝
    pauses_by_person: dict[str, list[dict]] = defaultdict(list)
    for row in rows["pauses"]:
        pauses_by_person[row["person"]].append(row)

    def pause_hits(person, service, day):
        hits = []
        for row in pauses_by_person.get(person, ()):
            if not (_parse_day(row["starts"]) <= day < _parse_day(row["ends"])):
                continue
            if row["service"] == "*" or row["service"] == service:
                hits.append(row)
        return hits

    # 计划服务日：* 表示所有纳入的街道，街道全集以责任街道台账为准
    calendar: list[dict] = list(rows["service_calendar"])
    streets = sorted({r["street"] for r in rows["jurisdictions"]})
    plan: dict[tuple[date, str], set[str]] = defaultdict(set)
    for row in calendar:
        if row["street"] == "*":
            for street in streets:
                plan[(_parse_day(row["day"]), row["service"])].add(street)
        else:
            plan[(_parse_day(row["day"]), row["service"])].add(row["street"])

    # 转介授权：按 (人, 服务, 日) 索引，区间有效
    referrals = list(rows["referrals"])

    def referral_for(person, service, day):
        for row in referrals:
            if (row["person"] == person and row["service"] == service
                    and _parse_day(row["starts"]) <= day < _parse_day(row["ends"])):
                return row
        return None

    # 回执：同一 receipt 取 as_of 可见最新一条；只看落在本观察窗口内的
    receipt_versions = _all_versions(rows["receipts"], ["receipt"])
    visible_receipts: list[dict] = []
    for versions in receipt_versions.values():
        seen = [v for v in versions if _parse_day(v["recorded"]) <= as_of_day]
        if not seen:
            continue
        seen.sort(key=lambda v: v["recorded"])
        visible_receipts.append(seen[-1])
    receipts_index: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for row in visible_receipts:
        performed = _parse_day(row["performed"])
        if window[0] <= performed < window[1]:
            receipts_index[(row["person"], row["service"], performed)].append(row)

    # 回访事实（as_of 可见），按 person/service 关联，保留全部字段
    contacts = [r for r in rows["contact_history"]
                if _parse_day(r["opened"]) <= as_of_day]

    exceptions: list[dict] = []
    opps_by_key: OrderedDict[tuple[str, str, str], Opportunity] = OrderedDict()

    # 逐计划日、逐街道、逐当期服务项目重建机会
    for (day, service), planned_streets in sorted(plan.items()):
        if not (window[0] <= day < window[1]):
            continue
        for person in sorted(juris_by_person):
            owner, peer = owner_at(person, day)
            if owner is None or owner not in planned_streets:
                continue
            filings = filings_in_force(person, day)
            if not filings:
                continue
            # 当期政策下，该服务项目必须由某个有效资格覆盖
            qualified_cats = sorted({
                f["category"] for f in filings
                if service in category_services.get(f["category"], set())
            })
            if not qualified_cats:
                continue
            pending_filings = sorted({f["filing"] for f in filings
                                      if f["status"] == "pending"
                                      and service in category_services.get(f["category"], set())})
            key = (person, service, _iso(day))
            if key in opps_by_key:  # 重叠资格去重：同一人同项目同日只留一个
                continue
            pause_rows = pause_hits(person, service, day)
            receipts_here = receipts_index.get((person, service, day), [])
            opp = Opportunity(
                person=person, service=service, day=_iso(day),
                owner=owner, peer=peer, categories=qualified_cats,
                paused=bool(pause_rows),
                pause_ids=[p["pause_id"] for p in pause_rows],
                eligibility_pending=bool(pending_filings),
                pending_filings=pending_filings,
                receipt_id=None, receipt_status=None, provider=None,
                referral=None, covered=False, gap_flag=None, gap_reason=None,
            )
            opps_by_key[key] = opp

            if opp.paused:
                # 暂停/拒绝按生效日期及项目范围扣除机会（不进分母）
                opp.gap_flag = "paused"
                opp.gap_reason = "暂停或书面拒绝生效，已从分母扣除：" + "、".join(
                    f"{p['pause_id']}({p['reason']})" for p in pause_rows)
            elif opp.eligibility_pending:
                opp.gap_flag = "eligibility_pending"
                opp.gap_reason = "资格审查尚未定案（" + "、".join(pending_filings) + "），机会暂不纳入分母"
            else:
                # 已确认资格的有效机会，进入分母；核验回执
                signed = [r for r in receipts_here if r["status"] == "signed"]
                pending_r = [r for r in receipts_here if r["status"] == "pending"]
                chosen = signed[0] if signed else None
                if chosen is not None:
                    referral = referral_for(person, service, day)
                    if chosen["referral"]:
                        if referral is None or referral["referral"] != chosen["referral"]:
                            exceptions.append({
                                "type": "receipt_without_valid_referral",
                                "receipt": chosen["receipt"], "person": person,
                                "service": service, "day": _iso(day),
                                "detail": "回执引用的转介在该日无有效授权，不能计入负责街道",
                            })
                        elif referral["provider"] != chosen["provider"]:
                            exceptions.append({
                                "type": "referral_provider_mismatch",
                                "receipt": chosen["receipt"], "person": person,
                                "service": service, "day": _iso(day),
                                "detail": "回执承办方与转介授权承办方不一致",
                            })
                        else:
                            opp.receipt_id, opp.receipt_status = chosen["receipt"], "signed"
                            opp.provider, opp.referral = chosen["provider"], chosen["referral"]
                            opp.covered = True
                    else:
                        if chosen["provider"] != owner:
                            exceptions.append({
                                "type": "cross_street_receipt_without_referral",
                                "receipt": chosen["receipt"], "person": person,
                                "service": service, "day": _iso(day),
                                "detail": "非责任街道承办且无转介授权，不予计数",
                            })
                        else:
                            opp.receipt_id, opp.receipt_status = chosen["receipt"], "signed"
                            opp.provider = chosen["provider"]
                            opp.covered = True
                else:
                    if pending_r:
                        row = pending_r[0]
                        opp.receipt_id, opp.receipt_status = row["receipt"], "pending"
                        opp.provider, opp.referral = row["provider"], row["referral"] or None
                        opp.gap_flag = "receipt_pending"
                        opp.gap_reason = f"回执 {row['receipt']} 待核实，暂不计入分子；成立后可解除本缺口"
                    else:
                        opp.gap_flag = "uncovered"
                        opp.gap_reason = "有有效资格且有计划服务机会，但无上门完成回执"
                # 同一机会出现多份回执属于台账异常（防止重复计数）
                if len(signed) > 1 or len(pending_r) > 1:
                    exceptions.append({
                        "type": "duplicate_receipt_for_opportunity",
                        "person": person, "service": service, "day": _iso(day),
                        "detail": "同一机会存在多份回执，只取一份有效回执，其余需人工核实",
                    })

    # 落在窗口内但未对上任何机会的回执：记录异常，绝不凭空计数
    matched = {o.receipt_id for o in opps_by_key.values() if o.receipt_id}
    for row in visible_receipts:
        performed = _parse_day(row["performed"])
        if not (window[0] <= performed < window[1]):
            continue
        if row["receipt"] in matched:
            continue
        person, service = row["person"], row["service"]
        owner, _ = owner_at(person, performed)
        reason = "无对应有效服务机会（暂停、资格不覆盖该项目、非计划日或责任街道不符）"
        if any(p["person"] == person and _parse_day(p["starts"]) <= performed < _parse_day(p["ends"])
               and (p["service"] == "*" or p["service"] == service)
               for p in rows["pauses"]):
            reason = "服务发生在暂停/拒绝生效区间内，不形成有效机会"
        exceptions.append({
            "type": "unmatched_receipt", "receipt": row["receipt"],
            "person": person, "service": service, "day": row["performed"],
            "status": row["status"], "owner_at_day": owner,
            "detail": reason,
        })

    weights = {r["peer"]: float(r["weight"]) for r in rows["comparison_weights"]}
    return _Snapshot(
        period=period, as_of=_iso(as_of_day), window=window,
        opportunities=list(opps_by_key.values()),
        receipts_used=matched, exceptions=exceptions, contacts=contacts,
        peers=sorted(weights), weights=weights,
    )


# ---------------------------------------------------------------------------
# 汇总：分类、街道、分组、去重总计、权重口径
# ---------------------------------------------------------------------------

def _in_denominator(opp: Opportunity) -> bool:
    """只有资格已定案且未暂停的机会进入覆盖总体（分母）。"""
    return not opp.paused and not opp.eligibility_pending


def _rate(items: Iterable[Opportunity]) -> _Rate:
    items = list(items)
    return _Rate(sum(1 for o in items if o.covered),
                 sum(1 for o in items if _in_denominator(o)))


def summarize(snap: _Snapshot) -> dict:
    opps = snap.opportunities
    denominator = [o for o in opps if _in_denominator(o)]
    by_category: dict[str, list[Opportunity]] = defaultdict(list)
    for o in denominator:
        for cat in o.categories:
            by_category[cat].append(o)
    by_street: dict[str, list[Opportunity]] = defaultdict(list)
    by_peer: dict[str, list[Opportunity]] = defaultdict(list)
    by_service: dict[str, list[Opportunity]] = defaultdict(list)
    for o in denominator:
        by_street[o.owner].append(o)
        by_peer[o.peer].append(o)
        by_service[o.service].append(o)

    # 构成权重口径：分组覆盖率按计划给定的构成权重合成；
    # 无可观察机会的分组只声明缺证，其权重保留、不按零参与、不重新归一化
    weighted_coverage = 0.0
    observed_weight = 0.0
    peer_rates = {}
    for peer in snap.peers:
        rate = _rate(by_peer.get(peer, []))
        peer_rates[peer] = {**rate.to_dict(), "weight": snap.weights[peer]}
        if rate.total:
            weighted_coverage += snap.weights[peer] * rate.rate
            observed_weight += snap.weights[peer]
    if observed_weight == 0.0:
        weighted_coverage = None
    missing_weight = round(sum(snap.weights.values()) - observed_weight, 6)
    if missing_weight:
        peer_rates["_missing_evidence_weight"] = missing_weight

    flags = defaultdict(int)
    for o in opps:
        flags[o.gap_flag or "covered"] += 1

    return {
        "period": snap.period,
        "as_of": snap.as_of,
        "window": {"from": _iso(snap.window[0]), "to": _iso(snap.window[1])},
        "dedup_total": _rate(denominator).to_dict(),
        "by_category": {cat: _rate(items).to_dict()
                        for cat, items in sorted(by_category.items())},
        "by_service": {svc: _rate(items).to_dict()
                       for svc, items in sorted(by_service.items())},
        "by_street": {st: _rate(items).to_dict()
                      for st, items in sorted(by_street.items())},
        "by_peer": peer_rates,
        "weighted_coverage": (None if weighted_coverage is None
                              else round(weighted_coverage, 6)),
        "excluded_from_denominator": {
            "paused": sum(1 for o in opps if o.paused),
            "eligibility_pending": sum(1 for o in opps if o.eligibility_pending),
        },
        "gap_flags": dict(sorted(flags.items())),
        "exceptions": snap.exceptions,
        "opportunities": [o.to_dict() for o in opps],
    }


def period_report(period: str, rows: dict, as_of: str | None = None) -> dict:
    snap = build_snapshot(period, rows, as_of)
    return summarize(snap)


# ---------------------------------------------------------------------------
# 两期同口径比较：人群构成变化、服务规则变化、同口径覆盖变化
# ---------------------------------------------------------------------------

def _common_pool(snap: _Snapshot, common_persons, common_services):
    return [o for o in snap.opportunities
            if _in_denominator(o)
            and o.person in common_persons
            and o.service in common_services]


def compare_periods(earlier: str, later: str, rows: dict) -> dict:
    snap_a = build_snapshot(earlier, rows)
    snap_b = build_snapshot(later, rows)
    rules_a = {(r["category"], r["service"])
               for r in rows["eligibility_rules"] if r["period"] == earlier}
    rules_b = {(r["category"], r["service"])
               for r in rows["eligibility_rules"] if r["period"] == later}
    common_rule_pairs = rules_a & rules_b
    common_categories = sorted({c for c, _ in common_rule_pairs})
    common_services = sorted({s for _, s in common_rule_pairs})
    # 两期都能确认资格（截止日已 approved 且覆盖共同项目）的人群
    persons_a = {o.person for o in snap_a.opportunities
                 if _in_denominator(o) and o.service in common_services}
    persons_b = {o.person for o in snap_b.opportunities
                 if _in_denominator(o) and o.service in common_services}
    common_persons = sorted(persons_a & persons_b)

    pool_a = _common_pool(snap_a, common_persons, common_services)
    pool_b = _common_pool(snap_b, common_persons, common_services)
    rate_a, rate_b = _rate(pool_a), _rate(pool_b)

    # 分组（peer）同口径覆盖；无可观察机会的基准组只声明缺证
    peers = sorted(set(snap_a.peers) | set(snap_b.peers))
    peer_rows = []
    for peer in peers:
        ga = [o for o in pool_a if o.peer == peer]
        gb = [o for o in pool_b if o.peer == peer]
        ra, rb = _rate(ga), _rate(gb)
        entry = {
            "peer": peer, "weight": snap_a.weights.get(peer, snap_b.weights.get(peer)),
            "earlier": ra.to_dict(), "later": rb.to_dict(),
            "observable": bool(ra.total and rb.total),
        }
        if ra.total and not rb.total:
            entry["evidence_gap"] = (
                f"{peer} 组在后期同口径下没有可观察机会，权重 {entry['weight']} "
                    "保留不参与重新分配，该部分比较缺证，不按零参与处理")
        elif not ra.total:
            entry["evidence_gap"] = f"{peer} 组在基准期无可观察机会，无法作基准比较"
        peer_rows.append(entry)

    # 计划权重推回的可比覆盖：组率按构成权重合成；缺证组的权重只保留、不偷偷换权重
    def weighted(pool):
        total = 0.0
        observed = 0.0
        missing = []
        for peer in peers:
            items = [o for o in pool if o.peer == peer]
            rate = _rate(items)
            w = snap_a.weights.get(peer, snap_b.weights.get(peer, 0.0))
            if rate.total == 0:
                missing.append({"peer": peer, "weight": w})
                continue
            total += w * rate.rate
            observed += w
        cov = total if observed else None
        return cov, missing

    wcov_a, miss_a = weighted(pool_a)
    wcov_b, miss_b = weighted(pool_b)

    # 分解：固定构成权重下，同口径覆盖效应 = Σ w_g·(r_bg − r_ag)；
    # 组间权重由计划固定，组内机会份额仅作构成变化的描述性证据。
    # 无可观察机会的分组不参与求和，其权重保留为缺证。
    decomposition = []
    for peer in peers:
        ra = _rate([o for o in pool_a if o.peer == peer])
        rb = _rate([o for o in pool_b if o.peer == peer])
        w = snap_a.weights.get(peer, snap_b.weights.get(peer, 0.0))
        if ra.total and rb.total:
            share_a = ra.total / rate_a.total
            share_b = rb.total / rate_b.total
            rate_effect = w * (rb.rate - ra.rate)
            decomposition.append({
                "peer": peer, "weight": w,
                "earlier_share": round(share_a, 6), "later_share": round(share_b, 6),
                "rate_effect": round(rate_effect, 6),
                "mix_evidence": ("组内机会份额变化 "
                                 f"{round(share_a, 4)} → {round(share_b, 4)}，"
                                 "固定权重不重新分配；构成净效应在池化桥的分块中体现"),
                "combined": round(rate_effect, 6),
            })
        else:
            decomposition.append({
                "peer": peer, "weight": w, "earlier_share": None,
                "later_share": None, "rate_effect": None,
                "combined": None,
                "evidence_gap": "该组缺少可观察机会，变化无法识别，权重保留为缺证",
            })

    full_a, full_b = _rate(snap_a.opportunities), _rate(snap_b.opportunities)
    common_delta = (wcov_b - wcov_a) if (wcov_a is not None and wcov_b is not None) else None

    # 后期分母的互斥穷尽三分块：同口径块 / 规则变化块 / 人群变化块
    added_rules = sorted(rules_b - rules_a)
    later_denom = [o for o in snap_b.opportunities if _in_denominator(o)]
    rule_block_b, common_block_b, population_block_b = [], [], []
    for o in later_denom:
        rule_only = all((cat, o.service) not in common_rule_pairs
                        for cat in o.categories)
        if rule_only:
            rule_block_b.append(o)
        elif o.person in common_persons and o.service in common_services:
            common_block_b.append(o)
        else:
            population_block_b.append(o)
    rule_rate = _rate(rule_block_b)
    pop_rate = _rate(population_block_b)

    # ---- 桥一：同口径加权桥（Σ w_g·r_g，单位为加权覆盖率）----
    weighted_bridge = []
    for row in decomposition:
        if row["combined"] is None:
            weighted_bridge.append({"peer": row["peer"], "weight": row["weight"],
                                    "status": "缺证：无可观察机会，权重保留，不按零参与"})
        else:
            weighted_bridge.append({
                "peer": row["peer"], "weight": row["weight"],
                "rate_effect": row["rate_effect"],
                "combined": row["combined"],
                "mix_evidence": row["mix_evidence"],
            })
    weighted_explained = sum(
        row["combined"] for row in weighted_bridge if "combined" in row)
    weighted_residual = round((common_delta or 0.0) - weighted_explained, 6)

    # ---- 桥二：全口径池化桥（按后期分母份额加权，单位为池化覆盖率）----
    # 全口径池化桥：分区恒等式 r_b − r_a = Σ s_block·(r_block − r_a)，
    # 三个互斥块穷尽观察分母，分量之和应等于全口径变化，残差预期为 0。
    common_share_b = rate_b.total / full_b.total
    rule_share_b = rule_rate.total / full_b.total
    pop_share_b = pop_rate.total / full_b.total
    common_block_rate = _rate(common_block_b)
    pooled_bridge = {
        "common_basis_component": round(
            common_share_b * (common_block_rate.rate - full_a.rate), 6),
        "rule_change_component": round(
            rule_share_b * ((rule_rate.rate or 0.0) - full_a.rate), 6),
        "population_change_component": round(
            pop_share_b * ((pop_rate.rate or 0.0) - full_a.rate), 6),
        "shares_in_later_denominator": {
            "common": round(common_share_b, 6),
            "rule_only": round(rule_share_b, 6),
            "population_only": round(pop_share_b, 6),
        },
    }
    full_delta = full_b.rate - full_a.rate
    pooled_residual = round(
        full_delta - sum(v for k, v in pooled_bridge.items()
                         if k.endswith("_component")), 6)

    # 证据待定块：截止日口径下资格待定、不进观察分母；其影响在 amendments 中跟踪，
    # 不参与池化桥求和（否则会与已穷尽的分母重复），只作缺证规模说明。
    pending_block_b = [o for o in snap_b.opportunities if o.eligibility_pending]
    pending_note = None
    if pending_block_b:
        pending_total = len(pending_block_b)
        pending_covered = sum(1 for o in pending_block_b if o.covered)
        pending_note = {
            "description": "截止日口径下资格待定、未纳入分母的潜在机会（定案影响见 amendments）",
            "covered": pending_covered, "opportunities": pending_total,
            "coverage": (round(pending_covered / pending_total, 6)
                         if pending_total else None),
            "counterfactual_denominator_if_approved": full_b.total + pending_total,
            "counterfactual_coverage_if_approved_unsigned": round(
                full_b.covered / (full_b.total + pending_total), 6),
            "note": "该块不进入池化桥求和；定案后的实际变化以 amendments 重放结果为准",
        }

    return {
        "earlier": earlier, "later": later,
        "comparable_scope": {
            "common_categories": common_categories,
            "common_services": common_services,
            "common_persons": common_persons,
            "rule_pairs_added_in_later": [{"category": c, "service": s}
                                          for c, s in added_rules],
        },
        "common_basis": {
            "earlier": rate_a.to_dict(), "later": rate_b.to_dict(),
            "weighted_earlier": round(wcov_a, 6) if wcov_a is not None else None,
            "weighted_later": round(wcov_b, 6) if wcov_b is not None else None,
            "earlier_missing_groups": miss_a, "later_missing_groups": miss_b,
            "delta": round(common_delta, 6) if common_delta is not None else None,
        },
        "peer_comparison": peer_rows,
        "decomposition": decomposition,
        "weighted_bridge": {
            "items": weighted_bridge,
            "explained_delta": round(weighted_explained, 6),
            "unexplained_residual": weighted_residual,
            "note": "同口径加权变化按组拆为覆盖效应与构成效应；缺证组不参与求和，其权重单列",
        },
        "rule_change_block": {
            "description": "仅后期政策新增资格-项目对带来的机会",
            **rule_rate.to_dict(),
        },
        "population_change_block": {
            "description": "后期出现但不在两期共同确认人群中的对象机会",
            **pop_rate.to_dict(),
        },
        "pending_evidence_block": pending_note,
        "pooled_bridge": {
            **pooled_bridge,
            "full_delta": round(full_delta, 6),
            "unexplained_residual": pooled_residual,
            "note": "全口径池化变化 = 同口径块 + 规则变化块 + 人群变化块；残差为零表示全部可解释",
        },
        "full_picture_change": {
            "earlier_dedup": full_a.to_dict(), "later_dedup": full_b.to_dict(),
            "delta": round(full_delta, 6),
        },
        "reconciliation_note": (
            "两个桥分别在加权口径与池化口径内自洽对账；未知分组只声明缺证并保留权重，"
                "不按零参与、不重新分配权重"),
    }


# ---------------------------------------------------------------------------
# 回访工作清单：只发给责任街道、只含未覆盖证据
# ---------------------------------------------------------------------------

def worklist(period: str, rows: dict, as_of: str | None = None) -> dict:
    snap = build_snapshot(period, rows, as_of)
    groups: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"services": defaultdict(list)})
    for o in snap.opportunities:
        if not _in_denominator(o) or o.covered:
            continue
        if o.gap_flag not in ("uncovered", "receipt_pending"):
            continue
        bucket = groups[(o.owner, o.person)]
        bucket["services"][o.service].append(o)

    contacts = snap.contacts
    items = []
    for (owner, person), bucket in sorted(groups.items()):
        services_block = []
        for service, opps in sorted(bucket["services"].items()):
            # 关联回访分两类：窗口内开启的正常关联；窗口后（截止日后补登记）
            # 针对本期缺口的回访保留为标记，避免重复派单，但不计为本期服务。
            # 窗口前的历史回访不关联到本期缺口。
            related = [c for c in contacts
                       if c["person"] == person and c["service"] == service
                       and _parse_day(c["opened"]) >= snap.window[0]]
            open_contact = next((c for c in related if not c["closed"]), None)
            open_contact = next((c for c in related if not c["closed"]), None)
            pending_receipts = sorted({o.receipt_id for o in opps
                                       if o.gap_flag == "receipt_pending"})
            services_block.append({
                "service": service,
                "gap_days": [o.day for o in opps],
                "gap_flags": sorted({o.gap_flag for o in opps}),
                "receipts_pending": pending_receipts,
                "day_details": [{
                    "day": o.day, "gap_flag": o.gap_flag,
                    "receipt_id": o.receipt_id,
                    "receipt_status": o.receipt_status,
                    "reason": o.gap_reason,
                } for o in opps],
                "evidence": [o.gap_reason for o in opps],
                "overturn_conditions": _overturn_conditions(opps),
                "related_contacts": [{
                    "contact": c["contact"], "owner": c["owner"],
                    "opened": c["opened"], "closed": c["closed"] or None,
                    "basis": c["basis"], "still_open": not c["closed"],
                    "owner_since_transferred": c["owner"] != owner,
                    "basis_filing": c["basis"],
                    "opened_after_window": _parse_day(c["opened"]) >= snap.window[1],
                    "in_period": snap.window[0] <= _parse_day(c["opened"]) < snap.window[1],
                } for c in related],
                "existing_open_contact": open_contact["contact"] if open_contact else None,
            })
        items.append({
            "owner": owner, "person": person,
            "peer": bucket["services"][next(iter(bucket["services"]))][0].peer,
            "gap_count": sum(len(v) for v in bucket["services"].values()),
            "services": services_block,
        })

    # 责任已转出的历史回访：旧站保留事实，补访归当前责任街道。
    # 当前责任按观察窗口最后一天的责任分段认定。
    window_end = snap.window[1] - timedelta(days=1)
    transferred_contacts = []
    for c in contacts:
        current_owner = None
        for row in rows["jurisdictions"]:
            if row["person"] != c["person"]:
                continue
            if _parse_day(row["starts"]) <= window_end < _parse_day(row["ends"]):
                current_owner = row["street"]
        if current_owner and c["owner"] != current_owner:
            transferred_contacts.append({
                "contact": c["contact"], "person": c["person"],
                "opened_by": c["owner"], "current_owner": current_owner,
                "service": c["service"], "basis": c["basis"],
                "period_owner_at_open": c["owner"],
                "closed": c["closed"] or None,
                "note": "责任已转出：旧站保留调查事实，当前补访由实际责任街道接手",
            })

    # 引用了资格类别的回访依据，若该 filing 最新结论的类别发生变化，需要更新依据
    basis_alerts = []
    registry_latest = _latest_by_key(rows["registry"], ["filing"])
    filing_latest = {r["filing"]: r for r in registry_latest}
    for c in contacts:
        filing = filing_latest.get(c["basis"])
        if filing is None:
            continue
        basis_versions = [v for v in rows["registry"] if v["filing"] == c["basis"]]
        cats = {v["category"] for v in basis_versions}
        if len(cats) > 1:
            basis_alerts.append({
                "contact": c["contact"], "person": c["person"],
                "filing": c["basis"],
                "note": ("依据资格的类别经复议发生变化：去重总覆盖不变，"
                         "但按类别报告与该回访依据须按最新类别更新"),
                "latest_category": filing["category"],
            })

    return {
        "period": period, "as_of": snap.as_of,
        "rule": "同一人可在一张回访中处理多个有关项目；只下发给当前责任街道且有未覆盖证据的对象",
        "visits": items,
        "transferred_contacts": transferred_contacts,
        "stale_basis_alerts": basis_alerts,
    }


def _overturn_conditions(opps: list[Opportunity]) -> list[str]:
    conditions = []
    if any(o.gap_flag == "receipt_pending" for o in opps):
        conditions.append("待核实回执经核实成立并满足当期服务规则 → 缺口解除，分子与覆盖相应上调")
    conditions.append("资格类别仅被更正 → 去重总覆盖不变，按类别报告与回访依据更新，缺口本身不解除")
    conditions.append("补访发生在下一季度 → 只改变下一期事实，不能回填本期覆盖")
    conditions.append("补充的上门完成须落在原计划日、由责任街道或有效转介承办且回执签字 → 才实质改变本期覆盖")
    return conditions


# ---------------------------------------------------------------------------
# 截止日后的修订：补签回执、资格复议对结论的影响
# ---------------------------------------------------------------------------

def amendments(period: str, rows: dict) -> dict:
    period_row = next(r for r in rows["periods"] if r["period"] == period)
    cutoff = _parse_day(period_row["cutoff"])
    window = (_parse_day(period_row["from"]), _parse_day(period_row["to"]))

    def overlaps_window(start: str, end: str) -> bool:
        return _clamp(_parse_day(start), _parse_day(end), *window) is not None

    # 只保留与本期窗口相交的资格/回执、以及在本期开启的回访
    events = []
    for versions in _all_versions(rows["registry"], ["filing"]).values():
        for row in versions:
            if (_parse_day(row["recorded"]) > cutoff
                    and overlaps_window(row["starts"], row["ends"])):
                events.append(("registry", row["recorded"], row["filing"], row))
    for versions in _all_versions(rows["receipts"], ["receipt"]).values():
        for row in versions:
            performed = _parse_day(row["performed"])
            if (_parse_day(row["recorded"]) > cutoff
                    and window[0] <= performed < window[1]):
                events.append(("receipt", row["recorded"], row["receipt"], row))
    for row in rows["contact_history"]:
        opened = _parse_day(row["opened"])
        if opened > cutoff and window[0] <= opened < window[1]:
            events.append(("contact", row["opened"], row["contact"], row))
    events.sort(key=lambda e: (e[1], e[0], e[2]))

    base = summarize(build_snapshot(period, rows, _iso(cutoff)))
    # 最新观察时点只取本期相关事件，避免把后续季度材料并入本期结论
    event_days = [_parse_day(e[1]) for e in events]
    latest_day = max(event_days, default=cutoff)
    latest = summarize(build_snapshot(period, rows, _iso(latest_day)))
    timeline = []
    for kind, when, key_id, row in events:
        if kind == "registry":
            prior = [v for v in rows["registry"]
                     if v["filing"] == key_id and _parse_day(v["recorded"]) < _parse_day(when)]
            prior.sort(key=lambda v: v["recorded"])
            prev = prior[-1] if prior else None
            if prev is None:
                impact = (f"新增资格结论 {row['status']}：批准后机会纳入分母并可能产生缺口")
            elif prev["category"] != row["category"]:
                impact = (f"资格类别更正 {prev['category']}→{row['category']}："
                          "去重总覆盖不变，按类别报告与引用该资格的回访依据须更新")
            elif prev["status"] != row["status"]:
                impact = (f"资格状态变化 {prev['status']}→{row['status']}："
                          "批准后机会纳入分母并可能产生新缺口")
            else:
                impact = "资格记录重复登记，结论不变"
        elif kind == "receipt":
            impact = "回执补签成立则对应待核实缺口解除，分子上调；无有效机会的回执仍不计数"
        else:
            impact = "新增回访事实：未决回访不代表服务完成，不改变本期覆盖"
        timeline.append({
            "type": kind, "recorded": when, "id": key_id, "row": row,
            "expected_impact": impact,
        })

    return {
        "period": period, "cutoff": _iso(cutoff),
        "as_of_cutoff": {
            "dedup_total": base["dedup_total"],
            "gap_flags": base["gap_flags"],
            "weighted_coverage": base["weighted_coverage"],
        },
        "latest": {
            "dedup_total": latest["dedup_total"],
            "gap_flags": latest["gap_flags"],
            "weighted_coverage": latest["weighted_coverage"],
        },
        "timeline": timeline,
        "note": "截止日后材料可改变结论：本块同时给出截止日口径与最新口径，便于区分当时判断与事后解除",
    }


# ---------------------------------------------------------------------------
# 文本摘要（CLI 辅助，机读以 JSON 为准）
# ---------------------------------------------------------------------------

def _fmt_rate(rate: dict) -> str:
    cov = "缺证" if rate["coverage"] is None else f"{rate['coverage']:.1%}"
    return f"{rate['covered']}/{rate['opportunities']}（{cov}）"


def render_text(report: dict) -> str:
    lines = []
    if "comparable_scope" in report:
        lines.append(f"同口径比较 {report['earlier']} → {report['later']}")
        cb = report["common_basis"]
        lines.append("  共同人群 " + "、".join(cb and report["comparable_scope"]["common_persons"]))
        lines.append(f"  同口径去重覆盖：{_fmt_rate(cb['earlier'])} → {_fmt_rate(cb['later'])}")
        for row in report["peer_comparison"]:
            mark = "（缺证：" + row["evidence_gap"] + "）" if "evidence_gap" in row else ""
            lines.append(f"  - {row['peer']}（权重{row['weight']}）："
                         f"{_fmt_rate(row['earlier'])} → {_fmt_rate(row['later'])}{mark}")
        lines.append(f"  全口径变化 {report['full_picture_change']['delta']:+.4f}，"
                     f"池化桥残差 {report['pooled_bridge']['unexplained_residual']:+.4f}，"
                     f"加权桥残差 {report['weighted_bridge']['unexplained_residual']:+.4f}")
        return "\n".join(lines)

    if "visits" in report:
        lines.append(f"回访工作清单（{report['period']}，截至 {report['as_of']}）")
        for visit in report["visits"]:
            services = "、".join(s["service"] for s in visit["services"])
            lines.append(f"  {visit['owner']} → {visit['person']}：{visit['gap_count']} 个缺口（{services}）")
        for row in report["transferred_contacts"]:
            lines.append(f"  转出：{row['contact']} 由 {row['opened_by']} 转 {row['current_owner']}（{row['person']}）")
        return "\n".join(lines)

    if "timeline" in report:
        lines.append(f"截止日后修订（{report['period']}，截止 {report['cutoff']}）")
        lines.append(f"  截止日口径 {_fmt_rate(report['as_of_cutoff']['dedup_total'])}；"
                     f"最新口径 {_fmt_rate(report['latest']['dedup_total'])}")
        for event in report["timeline"]:
            lines.append(f"  {event['recorded']} {event['type']} {event['id']}")
        return "\n".join(lines)

    lines.append(f"{report['period']} 覆盖报告（截至 {report['as_of']}）")
    lines.append(f"  去重总计：{_fmt_rate(report['dedup_total'])}")
    for cat, rate in report["by_category"].items():
        lines.append(f"  类别 {cat}：{_fmt_rate(rate)}")
    for street, rate in report["by_street"].items():
        lines.append(f"  街道 {street}：{_fmt_rate(rate)}")
    lines.append(f"  权重口径覆盖：{report['weighted_coverage']:.4f}"
                 if report["weighted_coverage"] is not None else "  权重口径覆盖：缺证")
    lines.append(f"  分母扣除：暂停 {report['excluded_from_denominator']['paused']}，"
                 f"资格待定 {report['excluded_from_denominator']['eligibility_pending']}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 命令行
# ---------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="上门服务覆盖缺口复核")
    parser.add_argument("command", choices=["report", "compare", "worklist", "amendments"])
    parser.add_argument("--period", help="report/worklist/amendments 使用的季度，如 Q3")
    parser.add_argument("--earlier", help="compare 基准季度，默认 Q2")
    parser.add_argument("--later", help="compare 后期季度，默认 Q3")
    parser.add_argument("--as-of", help="重放台账的观察时点（默认该期截止日）")
    parser.add_argument("--format", choices=["json", "text"], default="json")
    options = parser.parse_args(argv)

    rows = _load_rows()
    if options.command == "report":
        period = options.period or "Q3"
        result = period_report(period, rows, options.as_of)
    elif options.command == "compare":
        result = compare_periods(options.earlier or "Q2", options.later or "Q3", rows)
    elif options.command == "worklist":
        period = options.period or "Q3"
        result = worklist(period, rows, options.as_of)
    else:
        period = options.period or "Q3"
        result = amendments(period, rows)

    if options.format == "text":
        print(render_text(result))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
