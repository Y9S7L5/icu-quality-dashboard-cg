"""
ICU-18 / ICU-19 同期在科(census)口径 —— 纯逻辑测试（2026-12 口径变更）。

- _stay_gt_48h：ICU-19 分母的「停留 > 48h」排除（恰 48h 排除，与旧 <=48h 语义一致）
- _en_within_48h：ICU-19 分子的 48h 窗判定（必须有入科下界，入科前 EN 不算）
"""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta

from db import _en_within_48h, _stay_gt_48h


def _t(h=0, mi=0, s=0):
    return datetime(2026, 11, 1, h, mi, s)


# ---------------------------------------------------------------- _stay_gt_48h

def test_stay_exactly_48h_excluded():
    """恰 48h 不算 >48h —— 与旧口径 (stay - admit) <= 48h 排除一致。"""
    admit = _t()
    assert _stay_gt_48h(admit, admit + timedelta(hours=48)) is False


def test_stay_over_48h_included():
    admit = _t()
    assert _stay_gt_48h(admit, admit + timedelta(hours=48, seconds=1)) is True


def test_stay_under_48h_excluded():
    admit = _t()
    assert _stay_gt_48h(admit, admit + timedelta(hours=47)) is False


def test_stay_end_before_admit_excluded():
    """出科早于入科的脏数据必须排除。"""
    admit = _t(12)
    assert _stay_gt_48h(admit, admit - timedelta(hours=1)) is False


def test_stay_end_equals_admit_excluded():
    admit = _t(12)
    assert _stay_gt_48h(admit, admit) is False


def test_stay_missing_values_excluded():
    assert _stay_gt_48h(None, _t()) is False
    assert _stay_gt_48h(_t(), None) is False


# ---------------------------------------------------------------- _en_within_48h

def test_en_at_admit_counts():
    admit = _t()
    assert _en_within_48h(admit, admit) is True


def test_en_at_exact_48h_counts():
    admit = _t()
    assert _en_within_48h(admit, admit + timedelta(hours=48)) is True


def test_en_after_48h_fails():
    admit = _t()
    assert _en_within_48h(admit, admit + timedelta(hours=48, seconds=1)) is False


def test_en_before_admit_fails():
    """入科前的 EN 记录（如病房带入）不算本次在科 48h 内启动 —— 下界回归。"""
    admit = _t(10)
    assert _en_within_48h(admit, admit - timedelta(hours=2)) is False


def test_en_missing_fails():
    admit = _t()
    assert _en_within_48h(admit, None) is False
    assert _en_within_48h(None, _t()) is False


def test_carry_in_patient_en_before_period_start_still_counts():
    """原有患者（入科在期初前）的 EN 早于统计期起点，但仍应命中分子 —— 这是
    census 口径下把事件查询下界改到队列最早入科的目的。"""
    admit = datetime(2026, 10, 28, 8, 0, 0)   # 期初(11-01)之前入科
    en_start = datetime(2026, 10, 29, 8, 0, 0)  # 期初之前启动 EN
    assert _en_within_48h(admit, en_start) is True
