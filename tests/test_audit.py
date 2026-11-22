"""覆盖缺口复核引擎的业务规则测试。"""
import unittest

import audit


def rows():
    return audit._load_rows()


class Q2ReconstructionTest(unittest.TestCase):
    def setUp(self):
        self.report = audit.period_report("Q2", rows())

    def test_dedup_total(self):
        # 手工核算：10 个入分母机会，3 个已签字有效完成
        self.assertEqual(self.report["dedup_total"],
                         {"covered": 3, "opportunities": 10, "coverage": 0.3})

    def test_category_coverage_with_overlap_dedup(self):
        # H01 在 06-11 同时持 A、B 两类，同一 clean 机会在两类中各引用一次，
        # 但去重总计只算一个机会
        self.assertEqual(self.report["by_category"]["A"],
                         {"covered": 1, "opportunities": 2, "coverage": 0.5})
        self.assertEqual(self.report["by_category"]["B"],
                         {"covered": 3, "opportunities": 9,
                          "coverage": round(1 / 3, 6)})

    def test_streets_and_weighted_coverage(self):
        self.assertEqual(self.report["by_street"]["槐北"]["opportunities"], 6)
        self.assertEqual(self.report["by_street"]["环南"]["opportunities"], 4)
        # 0.7*1/3 + 0.3*1/4
        self.assertAlmostEqual(self.report["weighted_coverage"],
                               0.7 * (2 / 6) + 0.3 * (1 / 4), places=6)

    def test_pause_removes_opportunity_and_receipt_during_pause_not_counted(self):
        # H02 06-14 至 06-23 临时离家：06-21 bath 被扣除分母
        paused = [o for o in self.report["opportunities"]
                  if o["person"] == "H02" and o["day"] == "2026-06-21"]
        self.assertEqual(len(paused), 1)
        self.assertTrue(paused[0]["paused"])
        self.assertTrue(paused[0]["paused"] or paused[0]["eligibility_pending"])
        # 暂停期内的签字回执 R3 不能计入，作为异常列示
        unmatched = [e for e in self.report["exceptions"]
                     if e.get("receipt") == "R3"]
        self.assertEqual(len(unmatched), 1)
        self.assertEqual(unmatched[0]["type"], "unmatched_receipt")

    def test_denominator_exclusions(self):
        self.assertEqual(self.report["excluded_from_denominator"],
                         {"paused": 1, "eligibility_pending": 0})


class Q3CutoffReconstructionTest(unittest.TestCase):
    def setUp(self):
        self.report = audit.period_report("Q3", rows())  # 默认 as_of=截止日

    def test_dedup_total_at_cutoff(self):
        self.assertEqual(self.report["dedup_total"],
                         {"covered": 2, "opportunities": 24,
                          "coverage": round(2 / 24, 6)})

    def test_three_gap_flags_distinguished(self):
        flags = self.report["gap_flags"]
        self.assertEqual(flags["eligibility_pending"], 5)   # H05/F6 未决
        self.assertEqual(flags["receipt_pending"], 1)       # H03/R7 待核实
        self.assertEqual(flags["uncovered"], 21)            # 有资格无服务
        self.assertEqual(flags["paused"], 6)
        self.assertEqual(flags["covered"], 2)
        # 去重机会总数守恒：29 入分母（24 定案 + 5 待定）+ 6 暂停扣除 = 35
        self.assertEqual(sum(flags.values()), 35)

    def test_pending_eligibility_excluded_from_denominator(self):
        h05 = [o for o in self.report["opportunities"] if o["person"] == "H05"]
        self.assertEqual(len(h05), 5)
        self.assertTrue(all(o["eligibility_pending"] for o in h05))
        self.assertTrue(all(o["gap_flag"] == "eligibility_pending" for o in h05))
        self.assertTrue(all(o["covered"] is False for o in h05))

    def test_pending_receipt_is_gap_not_covered(self):
        h03 = [o for o in self.report["opportunities"]
               if o["person"] == "H03" and o["day"] == "2026-09-18"][0]
        self.assertEqual(h03["gap_flag"], "receipt_pending")
        self.assertFalse(h03["covered"])
        self.assertEqual(h03["receipt_id"], "R7")

    def test_referral_counted_to_owner_with_provider_retained(self):
        # R5 在 H01 助浴暂停期，不计；R6 在 09-27 有效，凭 J1 计入责任街道塔西
        r6 = [o for o in self.report["opportunities"]
              if o.get("receipt_id") == "R6"][0]
        self.assertTrue(r6["covered"])
        self.assertEqual(r6["owner"], "塔西")
        self.assertEqual(r6["provider"], "槐北")
        self.assertEqual(r6["referral"], "J1")

    def test_receipt_during_pause_not_counted(self):
        r5 = [e for e in self.report["exceptions"] if e.get("receipt") == "R5"]
        self.assertEqual(len(r5), 1)
        paused = [o for o in self.report["opportunities"]
                  if o["person"] == "H01" and o["day"] == "2026-09-24"][0]
        self.assertTrue(paused["paused"])

    def test_written_refusal_pause_scoped_to_service(self):
        # S2 仅暂停 bath：H01 的 clean 机会不受影响
        clean = [o for o in self.report["opportunities"]
                 if o["person"] == "H01" and o["service"] == "clean"]
        self.assertTrue(clean)
        self.assertTrue(all(not o["paused"] for o in clean))

    def test_jurisdiction_transfer_mid_period(self):
        # H01 09-18 起责任街道由槐北转塔西
        before = [o for o in self.report["opportunities"]
                  if o["person"] == "H01" and o["day"] == "2026-09-12"][0]
        after = [o for o in self.report["opportunities"]
                 if o["person"] == "H01" and o["day"] == "2026-09-18"][0]
        self.assertEqual(before["owner"], "槐北")
        self.assertEqual(after["owner"], "塔西")

    def test_weighted_coverage_and_missing_weight_handling(self):
        # 近郊（H05 待定、H06 整期暂停、H07 在环南但 H07 有资格）——
        # 环南 H07 有 5 个入分母机会，故两组均可观察
        self.assertAlmostEqual(
            self.report["weighted_coverage"],
            0.7 * (2 / 19) + 0.3 * (0 / 5), places=6)


class LatestAmendmentTest(unittest.TestCase):
    def setUp(self):
        self.latest = audit.period_report("Q3", rows(), as_of="2026-10-09")
        self.cutoff = audit.period_report("Q3", rows())

    def test_pending_receipt_later_signed_lifts_gap(self):
        h03 = [o for o in self.latest["opportunities"]
               if o["person"] == "H03" and o["day"] == "2026-09-18"][0]
        self.assertTrue(h03["covered"])
        self.assertEqual(h03["receipt_status"], "signed")

    def test_pending_eligibility_later_approved_enters_denominator(self):
        self.assertEqual(self.latest["dedup_total"],
                         {"covered": 3, "opportunities": 29,
                          "coverage": round(3 / 29, 6)})
        self.assertEqual(self.latest["excluded_from_denominator"]
                         ["eligibility_pending"], 0)

    def test_category_correction_keeps_dedup_total_but_moves_category(self):
        # F2 由 B 更正为 C：去重总覆盖不变，类别口径变化
        self.assertEqual(self.latest["dedup_total"]["opportunities"],
                         self.cutoff["dedup_total"]["opportunities"] + 5)
        self.assertEqual(self.latest["by_category"]["B"]["opportunities"], 11)
        self.assertEqual(self.latest["by_category"]["C"]["opportunities"], 15)

    def test_amendments_report_contrasts_two_views(self):
        amend = audit.amendments("Q3", rows())
        self.assertEqual(amend["as_of_cutoff"]["dedup_total"]["opportunities"], 24)
        self.assertEqual(amend["latest"]["dedup_total"]["opportunities"], 29)
        ids = {e["id"] for e in amend["timeline"]}
        # 仅含与 Q3 窗口相交且记录晚于截止日的材料；C02 在窗口外不计入
        self.assertEqual(ids, {"F2", "F6", "R7"})


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        self.cmp = audit.compare_periods("Q2", "Q3", rows())

    def test_comparable_scope_excludes_new_category_and_unconfirmed_persons(self):
        scope = self.cmp["comparable_scope"]
        self.assertEqual(scope["common_categories"], ["A", "B"])
        self.assertEqual(scope["common_services"], ["bath", "clean"])
        self.assertEqual(scope["common_persons"], ["H01", "H02", "H04"])
        self.assertEqual(scope["rule_pairs_added_in_later"],
                         [{"category": "C", "service": "bath"},
                          {"category": "C", "service": "clean"}])

    def test_common_basis_rates(self):
        cb = self.cmp["common_basis"]
        self.assertEqual(cb["earlier"],
                         {"covered": 2, "opportunities": 6,
                          "coverage": round(1 / 3, 6)})
        self.assertEqual(cb["later"],
                         {"covered": 2, "opportunities": 14,
                          "coverage": round(1 / 7, 6)})

    def test_missing_peer_group_not_zero_filled_or_reweighted(self):
        suburban = next(p for p in self.cmp["peer_comparison"]
                        if p["peer"] == "近郊")
        self.assertFalse(suburban["observable"])
        self.assertIn("evidence_gap", suburban)
        self.assertEqual(suburban["weight"], 0.3)
        # 缺证权重不参与加权求和
        self.assertEqual(self.cmp["common_basis"]["later_missing_groups"],
                         [{"peer": "近郊", "weight": 0.3}])

    def test_bridges_reconcile_with_zero_residual(self):
        self.assertEqual(self.cmp["weighted_bridge"]["unexplained_residual"], 0.0)
        self.assertEqual(self.cmp["pooled_bridge"]["unexplained_residual"], 0.0)

    def test_rule_change_block_is_disjoint(self):
        # C 类机会 10 个、全部未覆盖，构成规则变化块
        self.assertEqual(self.cmp["rule_change_block"]["opportunities"], 10)
        self.assertEqual(self.cmp["rule_change_block"]["covered"], 0)
        # 三分块份额穷尽后期观察分母
        shares = self.cmp["pooled_bridge"]["shares_in_later_denominator"]
        self.assertAlmostEqual(sum(shares.values()), 1.0, places=6)

    def test_pending_evidence_block_listed_separately(self):
        pending = self.cmp["pending_evidence_block"]
        self.assertEqual(pending["opportunities"], 5)
        self.assertEqual(pending["covered"], 0)


class WorklistTest(unittest.TestCase):
    def test_visits_only_to_responsible_owner_with_evidence(self):
        wl = audit.worklist("Q3", rows())
        owners = {(v["owner"], v["person"]) for v in wl["visits"]}
        # 已覆盖的 H01@09-27、H04@09-12 不下发；暂停/待定不下发
        self.assertNotIn(("塔西", "H04"), owners)
        self.assertIn(("塔西", "H03"), owners)
        self.assertIn(("环南", "H07"), owners)

    def test_one_visit_can_carry_multiple_services(self):
        wl = audit.worklist("Q3", rows())
        h03 = next(v for v in wl["visits"]
                   if v["owner"] == "塔西" and v["person"] == "H03")
        self.assertEqual({s["service"] for s in h03["services"]},
                         {"bath", "clean"})

    def test_existing_open_contact_suppresses_duplicate(self):
        wl = audit.worklist("Q3", rows())
        huaibei_h01 = next(v for v in wl["visits"]
                           if v["owner"] == "槐北" and v["person"] == "H01")
        bath = next(s for s in huaibei_h01["services"]
                    if s["service"] == "bath")
        self.assertEqual(bath["existing_open_contact"], "C01")

    def test_transferred_responsibility_keeps_facts_moves_followup(self):
        wl = audit.worklist("Q3", rows())
        c01 = next(c for c in wl["transferred_contacts"]
                   if c["contact"] == "C01")
        self.assertEqual(c01["opened_by"], "槐北")
        self.assertEqual(c01["current_owner"], "塔西")

    def test_stale_basis_alert_for_category_reconsideration(self):
        wl = audit.worklist("Q3", rows(), as_of="2026-10-09")
        alert = next(a for a in wl["stale_basis_alerts"]
                     if a["contact"] == "C01")
        self.assertEqual(alert["latest_category"], "C")

    def test_overturn_conditions_explained(self):
        wl = audit.worklist("Q3", rows())
        h03 = next(v for v in wl["visits"]
                   if v["owner"] == "塔西" and v["person"] == "H03")
        clean = next(s for s in h03["services"] if s["service"] == "clean")
        self.assertIn("receipt_pending", clean["gap_flags"])
        self.assertEqual(clean["receipts_pending"], ["R7"])
        self.assertTrue(any("下一季度" in x for x in clean["overturn_conditions"]))

    def test_pending_receipt_later_signed_lifts_only_that_gap(self):
        cutoff = audit.worklist("Q3", rows())
        latest = audit.worklist("Q3", rows(), as_of="2026-10-09")
        cutoff_h03 = next(v for v in cutoff["visits"]
                          if v["person"] == "H03" and v["owner"] == "塔西")
        self.assertEqual(cutoff_h03["gap_count"], 5)
        # R7 成立后仅 09-18 clean 缺口解除，其余 4 个缺口仍在
        latest_h03 = next(v for v in latest["visits"]
                          if v["person"] == "H03" and v["owner"] == "塔西")
        self.assertEqual(latest_h03["gap_count"], 4)
        clean = next(s for s in latest_h03["services"] if s["service"] == "clean")
        self.assertNotIn("2026-09-18", clean["gap_days"])

    def test_closed_prior_period_contact_not_counted_as_service(self):
        # Q2 已关闭回访 C03/C04 不出现在 Q3 缺口关联里
        wl = audit.worklist("Q3", rows())
        related = {c["contact"] for v in wl["visits"]
                   for s in v["services"] for c in s["related_contacts"]}
        self.assertNotIn("C03", related)
        self.assertNotIn("C04", related)

    def test_post_window_contact_kept_as_marker_not_service(self):
        # C02 在 Q3 窗口后开启（截止日后补登记），保留为标记避免重复派单，
        # 但不计为本期服务、也不进入 amendments 窗口内事件
        wl = audit.worklist("Q3", rows(), as_of="2026-10-09")
        h03 = next(v for v in wl["visits"]
                   if v["person"] == "H03" and v["owner"] == "塔西")
        clean = next(s for s in h03["services"] if s["service"] == "clean")
        c02 = next(c for c in clean["related_contacts"] if c["contact"] == "C02")
        self.assertTrue(c02["opened_after_window"])
        self.assertFalse(c02["in_period"])
        self.assertEqual(clean["existing_open_contact"], "C02")
        amend = audit.amendments("Q3", rows())
        self.assertNotIn("C02", {e["id"] for e in amend["timeline"]})


class ReceiptIntegrityTest(unittest.TestCase):
    def test_latest_recorded_version_wins(self):
        # R7 同一回执有 pending/signed 两版，截止日只见 pending，10-09 见 signed
        cutoff = audit.period_report("Q3", rows())
        r7 = next(o for o in cutoff["opportunities"]
                  if o["person"] == "H03" and o["day"] == "2026-09-18")
        self.assertEqual(r7["receipt_status"], "pending")

    def test_referral_authorization_required_for_cross_street(self):
        report = audit.period_report("Q3", rows(), as_of="2026-10-09")
        # 所有跨街道计数的回执都必须带有效转介
        for o in report["opportunities"]:
            if o["covered"] and o["provider"] != o["owner"]:
                self.assertIsNotNone(o["referral"])


if __name__ == "__main__":
    unittest.main()
