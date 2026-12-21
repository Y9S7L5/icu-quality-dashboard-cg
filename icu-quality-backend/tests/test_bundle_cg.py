# -*- coding: utf-8 -*-
"""ICU-05 cg 诊断时间锚点口径（bundle_cg）纯函数测试 — 无 Mongo。"""
from datetime import datetime, timedelta

from config.bundle_rules import CG_CONFIRM_DIAG_KEYWORDS, CG_SHOCK_DIAG_KEYWORDS
from scoring.bundle_cg import (
    filter_cg_denominator_stays,
    evaluate_cg_windows,
    R_EXAM_MISSING, R_EXAM_LATE, R_ANTIBIOTIC, R_AB_LATE,
    R_FLUID, R_RECHECK, R_VASO, R_CVP, R_CASCADE_1H,
)

# 月边界（naive UTC 帧，与 tzutil utc_day_start/end 同构的简化值）
M_START = datetime(2026, 6, 1)
M_END = datetime(2026, 6, 30, 23, 59, 59)


def _stay(diagnosis_list=None, admit=datetime(2026, 6, 10, 8), discharge=None,
          clinical="脓毒性休克;脓毒血症"):
    return {
        "_id": "id1", "mrn": "M001", "hisPid": "H001",
        "icuAdmissionTime": admit, "icuDischargeTime": discharge,
        "deptCode": "ICU01",
        "diagnosisHistoryList": diagnosis_list or [],
        "clinicalDiagnosis": clinical,
    }


# ============================================================
# 分母筛选（诊断列表最早命中 → 归最早诊断月）
# ============================================================

def test_hit_in_month_included_earliest_wins():
    stays = [_stay([{"diagnosis": "感染性休克", "time": datetime(2026, 6, 12)},
                    {"diagnosis": "脓毒性休克", "time": datetime(2026, 6, 3)}])]
    out = filter_cg_denominator_stays(stays, M_START, M_END)
    assert len(out) == 1
    assert out[0]["cg_diag_hit_time"] == datetime(2026, 6, 3)
    assert out[0]["cg_diag_path"] == "diagnosis_history_list"


def test_earliest_hit_month_attraction():
    """最早诊断在 5 月（列表另有 6 月命中）→ 归 5 月，6 月分母不含。"""
    stays = [_stay([{"diagnosis": "感染性休克", "time": datetime(2026, 6, 12)},
                    {"diagnosis": "脓毒性休克", "time": datetime(2026, 5, 3)}])]
    assert filter_cg_denominator_stays(stays, M_START, M_END) == []
    # 同一患者在 5 月查询下入组
    assert len(filter_cg_denominator_stays(
        stays, datetime(2026, 5, 1), datetime(2026, 5, 31, 23, 59, 59))) == 1


def test_hit_outside_month_excluded():
    stays = [_stay([{"diagnosis": "感染性休克", "time": datetime(2026, 7, 1)}]),
             _stay([{"diagnosis": "脓毒性休克", "time": datetime(2026, 5, 31)}])]
    assert filter_cg_denominator_stays(stays, M_START, M_END) == []


def test_history_hit_ignores_clinical_gate():
    """新口径：诊断列表命中即入组，不要求 clinicalDiagnosis 命中。"""
    stays = [_stay([{"diagnosis": "脓毒性休克", "time": datetime(2026, 6, 12)}],
                   clinical="肺部感染;Ⅱ型呼吸衰竭")]
    out = filter_cg_denominator_stays(stays, M_START, M_END)
    assert len(out) == 1
    assert out[0]["cg_diag_hit_time"] == datetime(2026, 6, 12)


def test_old_confirm_keywords_only_not_included():
    """列表只有 脓毒血症/败血症（旧确诊关键词）→ 不进新分母。"""
    stays = [_stay([{"diagnosis": "脓毒血症", "time": datetime(2026, 6, 12)}],
                   clinical="脓毒血症"),
             _stay([{"diagnosis": "败血症", "time": datetime(2026, 6, 12)}],
                   clinical="败血症")]
    assert filter_cg_denominator_stays(stays, M_START, M_END) == []


def test_no_history_falls_back_to_admission_month():
    """诊断列表无命中 + clinicalDiagnosis 命中 → 按 icuAdmissionTime 归月。"""
    stays = [_stay(None, admit=datetime(2026, 6, 10, 8))]
    out = filter_cg_denominator_stays(stays, M_START, M_END)
    assert len(out) == 1
    assert out[0]["cg_diag_hit_time"] == datetime(2026, 6, 10, 8)
    assert out[0]["cg_diag_path"] == "clinical_diagnosis_fallback"
    assert "脓毒性休克" in out[0]["cg_diag_text"]
    # 入科在月外 → 不入本月分母
    stays = [_stay([], admit=datetime(2026, 5, 20)),
             _stay(None, admit=datetime(2026, 7, 2))]
    assert filter_cg_denominator_stays(stays, M_START, M_END) == []


def test_no_history_no_clinical_hit_excluded():
    stays = [_stay(None, clinical="肺部感染")]
    assert filter_cg_denominator_stays(stays, M_START, M_END) == []


def test_invalid_time_entries_skipped():
    """time 缺失/非 datetime 的条目跳过，取有效最早命中。"""
    stays = [_stay([
        {"diagnosis": "脓毒性休克", "time": None},
        {"diagnosis": "脓毒性休克", "time": "2026-06-15"},
        {"diagnosis": "感染性休克", "time": datetime(2026, 6, 8)},
    ])]
    out = filter_cg_denominator_stays(stays, M_START, M_END)
    assert out[0]["cg_diag_hit_time"] == datetime(2026, 6, 8)


def test_keywords_constant_is_exactly_two():
    """新关键词仅两词；旧确诊关键词元组保持不变（default 不受影响）。"""
    assert CG_SHOCK_DIAG_KEYWORDS == ("脓毒性休克", "感染性休克")
    assert CG_CONFIRM_DIAG_KEYWORDS == ("脓毒血症", "败血症", "感染性休克")


# ============================================================
# 1/3/6h 窗口判定（诊断时间锚点，三窗独立）
# ============================================================

T0 = datetime(2026, 6, 10, 8)


def _ev(**kw):
    base = {"lab_time": None, "lab_name": "", "abx_time": None,
            "fluid_time": None, "vaso_time": None,
            "lac3": None, "lac6": None, "bg_count_3h": 0, "cvp_time": None}
    base.update(kw)
    return base


def _full_fast():
    """全部 30 分钟内完成（含液体与升压药）→ 三窗全过。"""
    return _ev(lab_time=T0 + timedelta(minutes=10), lab_name="ICU血气",
               abx_time=T0 + timedelta(minutes=20),
               fluid_time=T0 + timedelta(minutes=25),
               vaso_time=T0 + timedelta(minutes=30))


def test_all_within_1h_all_windows_pass():
    r = evaluate_cg_windows(T0, _full_fast())
    for n in (1, 3, 6):
        assert r[f"bundle_{n}h"]["finish"] is True
        assert r[f"bundle_{n}h"]["reasons"] == []


def test_nested_window_cascade():
    """≤1h 的时间证据自动满足 3h/6h 窗（嵌套窗口）。"""
    r = evaluate_cg_windows(T0, _full_fast())
    assert r["bundle_1h"]["a1"] is True and r["bundle_1h"]["b3"] is True
    assert r["bundle_3h"]["step1"] is True and r["bundle_6h"]["step2"] is True


def test_lab_at_2h_fails_1h_then_cascades():
    """检验 2h 才做：1h 未完成 → 3h/6h 级联未完成（自身证据仍全过）。"""
    ev = _full_fast()
    ev["lab_time"] = T0 + timedelta(hours=2)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is False
    assert R_EXAM_LATE in r["bundle_1h"]["reasons"]
    for n in (3, 6):
        w = r[f"bundle_{n}h"]
        assert w["finish"] is False
        assert w["reasons"][0] == R_CASCADE_1H
        # 自身证据判定不受级联影响（3h 检验 2h ≤3h 仍为过）
        assert w["step1"] is True and w["step2"] is True and w["step3"] is True
        # 根因 = 1h 的具体原因，供界面「为啥没完成」展示
        assert w["cascade_from"] == "1h"
        assert w["cascade_reasons"] == [R_EXAM_LATE]


def test_lab_at_7h_fails_all_windows():
    ev = _full_fast()
    ev["lab_time"] = T0 + timedelta(hours=7)
    r = evaluate_cg_windows(T0, ev)
    for n in (1, 3, 6):
        assert r[f"bundle_{n}h"]["finish"] is False
        assert R_EXAM_LATE in r[f"bundle_{n}h"]["reasons"]


def test_missing_lab_all_windows():
    ev = _full_fast()
    ev["lab_time"] = None
    r = evaluate_cg_windows(T0, ev)
    for n in (1, 3, 6):
        assert R_EXAM_MISSING in r[f"bundle_{n}h"]["reasons"]


def test_abx_missing_and_late():
    ev = _full_fast()
    ev["abx_time"] = None
    r = evaluate_cg_windows(T0, ev)
    assert R_ANTIBIOTIC in r["bundle_1h"]["reasons"]
    # 抗生素缺失 → 1h 未完成 → 3h/6h 级联未完成
    assert r["bundle_3h"]["finish"] is False
    assert r["bundle_6h"]["finish"] is False
    assert r["bundle_3h"]["reasons"][0] == R_CASCADE_1H
    ev["abx_time"] = T0 + timedelta(hours=4)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is False and R_AB_LATE in r["bundle_1h"]["reasons"]
    assert r["bundle_3h"]["finish"] is False and R_AB_LATE in r["bundle_3h"]["reasons"]
    # 4h ≤6h：6h 自身证据全过，但 1h 未完成 → 级联未完成
    assert r["bundle_6h"]["finish"] is False
    assert r["bundle_6h"]["reasons"] == [R_CASCADE_1H]
    assert r["bundle_6h"]["cascade_reasons"] == [R_AB_LATE]


def test_cascade_keeps_own_reasons():
    """1h 未完成且 3h 自身也未达标：级联码在前，自身原因码保留。"""
    ev = _full_fast()
    ev["lab_time"] = T0 + timedelta(hours=2)   # 1h 检验超窗
    ev["fluid_time"] = None                     # 3h 液体缺失
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is False
    w3 = r["bundle_3h"]
    assert w3["finish"] is False
    assert w3["reasons"][0] == R_CASCADE_1H
    assert R_FLUID in w3["reasons"]
    assert w3["cascade_reasons"] == [R_EXAM_LATE]
    # 6h 自身无液体要求 → 只有级联码
    w6 = r["bundle_6h"]
    assert w6["finish"] is False
    assert w6["reasons"] == [R_CASCADE_1H]
    assert w6["cascade_reasons"] == [R_EXAM_LATE]


def test_fluid_only_required_for_3h():
    """复方氯化钠缺失 → 只打 3h；1h/6h 不受影响（6h 不累计 3h 液体项）。"""
    ev = _full_fast()
    ev["fluid_time"] = None
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is True
    assert r["bundle_3h"]["finish"] is False
    assert R_FLUID in r["bundle_3h"]["reasons"]
    assert r["bundle_6h"]["finish"] is True


def test_fluid_late_fails_3h():
    ev = _full_fast()
    ev["fluid_time"] = T0 + timedelta(hours=4)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_3h"]["finish"] is False
    assert R_FLUID in r["bundle_3h"]["reasons"]


def test_lactate_gt2_requires_recheck_within_3h():
    ev = _full_fast()
    ev["lac3"] = 3.5
    ev["lac6"] = 3.5
    ev["bg_count_3h"] = 1  # 仅首条血气
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is True  # 乳酸条件不作用于 1h
    assert r["bundle_3h"]["finish"] is False
    assert R_RECHECK in r["bundle_3h"]["reasons"]
    assert r["bundle_6h"]["finish"] is True  # 6h 不要求复查血气
    # 血气 ≥2 次 → 3h 过
    ev["bg_count_3h"] = 2
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_3h"]["finish"] is True


def test_lactate_le2_no_recheck_needed():
    ev = _full_fast()
    ev["lac3"] = 1.5
    ev["lac6"] = 1.5
    ev["bg_count_3h"] = 1
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_3h"]["finish"] is True


def test_lactate_gt4_requires_cvp_within_6h():
    ev = _full_fast()
    ev["lac3"] = 5.0
    ev["lac6"] = 5.0
    ev["bg_count_3h"] = 2
    ev["cvp_time"] = None
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_3h"]["finish"] is True   # >4 不触发 3h 项
    assert r["bundle_6h"]["finish"] is False
    assert R_CVP in r["bundle_6h"]["reasons"]
    ev["cvp_time"] = T0 + timedelta(hours=5)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_6h"]["finish"] is True


def test_vaso_only_required_for_6h():
    ev = _full_fast()
    ev["vaso_time"] = None
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is True
    assert r["bundle_3h"]["finish"] is True
    assert r["bundle_6h"]["finish"] is False
    assert R_VASO in r["bundle_6h"]["reasons"]


def test_vaso_late_fails_6h():
    ev = _full_fast()
    ev["vaso_time"] = T0 + timedelta(hours=7)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_6h"]["finish"] is False
    assert R_VASO in r["bundle_6h"]["reasons"]


def test_all_missing_reasons():
    r = evaluate_cg_windows(T0, _ev())
    for n in (1, 3, 6):
        assert r[f"bundle_{n}h"]["finish"] is False
    assert r["bundle_1h"]["reasons"] == [R_EXAM_MISSING, R_ANTIBIOTIC]
    assert R_FLUID in r["bundle_3h"]["reasons"]
    assert R_VASO in r["bundle_6h"]["reasons"]


def test_boundary_exactly_1h_counts():
    """恰在 T0+1h（闭区间）算 1h 达标。"""
    ev = _full_fast()
    ev["lab_time"] = T0 + timedelta(hours=1)
    ev["abx_time"] = T0 + timedelta(hours=1)
    r = evaluate_cg_windows(T0, ev)
    assert r["bundle_1h"]["finish"] is True
