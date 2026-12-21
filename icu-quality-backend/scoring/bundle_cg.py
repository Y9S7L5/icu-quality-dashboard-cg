# -*- coding: utf-8 -*-
"""
ICU-05 cg 变体口径（2026-12 诊断时间锚点重做）。

仅当 BUNDLE_HOSPITAL_VARIANT == "cg" 时启用（db.get_bundle_data_v2 顶部短路），
default 变体完全不经过本模块。

分母（按月 M，人次口径）:
  - 主路径：patient.diagnosisHistoryList[].diagnosis 含 CG_SHOCK_DIAG_KEYWORDS
    （脓毒性休克 / 感染性休克）→ 取最早一条的 time（列表升序语义），该时间
    落在月 M 才入组（月归属 = 最早诊断时间所在月，不再要求在科重叠月内命中）
  - 兜底：诊断列表无命中但 clinicalDiagnosis 命中 → 按 icuAdmissionTime 归月
  - 无任何临床门控（不要求器官障碍 / 感染证据 / Sepsis-3 休克确认）

T0 = 最早诊断命中时间（兜底 = 入科时间），检验/用药全部相对 T0 判窗。

分子窗口（2026-12 新口径，三个窗口各自独立判定证据，不级联包含）:
  1h = ①检验 ≤1h ②抗生素 ≤1h
  3h = 检验 ≤3h ∧ 抗生素 ≤3h ∧ 复方氯化钠 ≤3h
       ∧（乳酸>2 → 3h 内血气 ≥2 次（复查血气））
  6h = 检验 ≤6h ∧ 抗生素 ≤6h ∧ 去甲肾上腺/间羟胺 ≤6h
       ∧（乳酸>4 → T0 后 6h 内 bedside param_cvp 非空）

完成级联（2026-12 追加）:
  1h finish=False → 3h/6h 强制 finish=False（即使其自身证据全过）。
  级联窗 reasons[0] = H1_NOT_MET，另带 cascade_from="1h" /
  cascade_reasons=1h 的具体原因码，供界面展示「为啥没完成」。

  - 检验：DataCenter VI_ICU_EXAM，name 含 血气|细菌培养|血培养；
    时间 = collectTime（缺则 recvTime，再缺则 authTime）；只取 T0 之后第一条，
    其时间判 1/3/6h（≤1h 则 3h/6h 窗自然也满足——嵌套窗口）
  - 抗生素/复方氯化钠/升压药：SmartCare drugExe.drugList.name 关键词，
    时间 = startTime（缺则 planStartTime，再缺则 orderTime），取 T0 后第一条
  - 乳酸：VI_ICU_EXAM_ITEM itemCode=11422，经 reportID 关联回检验时间
    （回退 authTime）；乳酸>2 触发 3h 复查血气，>4 触发 6h CVP
  - CVP：bedside code=param_cvp，strVal 非空，time ∈ (T0, T0+6h]

判定为二值（缺证据 = False，无 None 态）；原因码:
  EXAM_MISSING / EXAM_LATE / ANTIBIOTIC_MISSING / AB_LATE /
  FLUID_MISSING / RECHECK_BGA_MISSING / VASO_MISSING / CVP_MISSING
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

from config.bundle_rules import CG_ORDER_KEYWORDS, CG_SHOCK_DIAG_KEYWORDS
from tzutil import utc_day_start, utc_day_end_wide

logger = logging.getLogger(__name__)

# ---- 抗生素关键词（与 db.judge_bundle_v3_for_patient 共用，单一来源）----
ABX_KEYWORDS = [
    '头孢', '培南', '青霉', '万古', '阿奇', '左氧', '莫西',
    '甲硝唑', '奥硝唑', '利奈', '替考', '磷霉素', '美罗',
    '亚胺', '厄他', '哌酮', '他唑', '舒巴坦', '氨苄', '哌拉',
    '阿莫', '克拉', '多西', '米诺', '替加', '达托', '夫西',
    '磺胺', '呋喃', '吡哌', '诺氟', '环丙', '氧氟',
]
NON_ABX_KEYWORDS = ['肝素', '低分子', '华法林', '阿司匹林', '氯吡格雷',
                    '维生素', '氯化钾', '胰岛素', '碳酸氢钠', '呋塞米',
                    '甘露醇', '地塞米松', '甲泼尼龙', '丙泊酚', '咪达唑仑',
                    '芬太尼', '瑞芬太尼', '右美托咪定', '吗啡', '布洛芬',
                    '对乙酰氨基酚', '皮试', '皮试剂']

# ---- 检验/用药关键词（2026-12 口径；业务代码禁止硬编码）----
LAB_POOL_KEYWORDS = ("血气", "细菌培养", "血培养")   # VI_ICU_EXAM.name 检验池
LACTATE_ITEM_CODE = "11422"                          # VI_ICU_EXAM_ITEM 乳酸
FLUID_KEYWORD = "复方氯化钠"                         # 3h 液体
VASO_KEYWORDS = ("去甲肾上腺", "间羟胺")             # 6h 升压药
CVP_BEDSIDE_CODE = "param_cvp"                      # 6h 中心静脉压
LACTATE_RECHECK_THRESHOLD = 2.0                     # 乳酸>2 → 3h 复查血气
LACTATE_CVP_THRESHOLD = 4.0                         # 乳酸>4 → 6h 测 CVP
# 分母在科记录取窗（最早诊断可能早于/晚于本次在科，前后各留 90 天）
DEN_STAY_LOOKBACK_DAYS = 90
# 证据抓取上界（窗口最长 6h；留足展示/晚判余量）
EVIDENCE_LOOKAHEAD_DAYS = 7

# ---- 原因码 ----
R_EXAM_MISSING = "EXAM_MISSING"
R_EXAM_LATE = "EXAM_LATE"
R_ANTIBIOTIC = "ANTIBIOTIC_MISSING"
R_AB_LATE = "AB_LATE"
R_FLUID = "FLUID_MISSING"
R_RECHECK = "RECHECK_BGA_MISSING"
R_VASO = "VASO_MISSING"
R_CVP = "CVP_MISSING"
# 完成级联：1h 未完成 → 3h/6h 自动未完成（界面原因码，非证据项）
R_CASCADE_1H = "H1_NOT_MET"

_BGA_RE = re.compile(CG_ORDER_KEYWORDS["blood_gas"])  # ICU血气
_LAB_RE = re.compile("|".join(re.escape(k) for k in LAB_POOL_KEYWORDS))
_ABX_RE = re.compile("|".join(re.escape(k) for k in ABX_KEYWORDS))
_NON_ABX_RE = re.compile("|".join(re.escape(k) for k in NON_ABX_KEYWORDS))
_VASO_RE = re.compile("|".join(re.escape(k) for k in VASO_KEYWORDS))

WINDOWS = (1, 3, 6)
_H = timedelta(hours=1)


def _naive_utc(dt):
    """归一到 naive UTC 帧（存储帧铁律）；非 datetime → None。"""
    if dt is None or not isinstance(dt, datetime):
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _exam_eff(doc: dict):
    """VI_ICU_EXAM 有效时间：collectTime → recvTime → authTime。
    返回 (time, field)，无有效时间 → (None, None)。field 供数据源溯源展示。"""
    for key in ("collectTime", "recvTime", "authTime"):
        t = _naive_utc(doc.get(key))
        if t is not None:
            return t, key
    return None, None


def _drug_start(doc: dict):
    """drugExe 开始时间：startTime → planStartTime → orderTime。
    返回 (time, field)，供数据源溯源展示。"""
    for key in ("startTime", "planStartTime", "orderTime"):
        t = _naive_utc(doc.get(key))
        if t is not None:
            return t, key
    return None, None


# ============================================================
# 纯函数：分母筛选
# ============================================================

def filter_cg_denominator_stays(stays: list, month_start: datetime,
                                month_end: datetime) -> list:
    """按「诊断列表最早命中归月」筛选在科记录。

    主路径：diagnosisHistoryList 中含关键词的条目取最早 time，
    该 time 落在 [month_start, month_end] 才入组（月归属 = 最早诊断月，
    与在科重叠月无关——查询侧已放宽取窗）。
    兜底：列表无命中 → clinicalDiagnosis 命中且 icuAdmissionTime 在月内。

    stays: get_icu_denominator_stays 同形状。返回 enrich 后的行（附加
    cg_diag_hit_time / cg_diag_text / cg_diag_path）。
    """
    out = []
    for stay in stays or []:
        hist = stay.get("diagnosisHistoryList") or []
        hits = []
        for d in hist:
            if not isinstance(d, dict):
                continue
            t = _naive_utc(d.get("time"))
            text = str(d.get("diagnosis") or "")
            if t is None:
                continue
            if any(kw in text for kw in CG_SHOCK_DIAG_KEYWORDS):
                hits.append((t, text))

        if hits:
            # 列表升序取最早一次，最早诊断时间所在月 = 归属月
            hits.sort(key=lambda x: x[0])
            hit_time, hit_text = hits[0]
            if not (month_start <= hit_time <= month_end):
                continue
            path = "diagnosis_history_list"
        else:
            # 兜底：诊断列表无命中 → 当前诊断命中关键词按入科时间归月
            clin_text = str(stay.get("clinicalDiagnosis") or "")
            if not any(kw in clin_text for kw in CG_SHOCK_DIAG_KEYWORDS):
                continue
            t0 = _naive_utc(stay.get("icuAdmissionTime"))
            if t0 is None or not (month_start <= t0 <= month_end):
                continue
            hit_time, hit_text = t0, clin_text
            path = "clinical_diagnosis_fallback"

        row = dict(stay)
        row["cg_diag_hit_time"] = hit_time
        row["cg_diag_text"] = hit_text
        row["cg_diag_path"] = path
        out.append(row)
    return out


# ============================================================
# 纯函数：1/3/6h 窗口判定（诊断时间锚点，三窗独立）
# ============================================================

def evaluate_cg_windows(t0: datetime, ev: dict) -> dict:
    """按 T0（最早诊断时间）判定 1h/3h/6h（二值，三窗独立）。

    ev: {lab_time, abx_time, fluid_time, vaso_time,
         lac3, lac6, bg_count_3h, cvp_time}
      - lab_time / abx_time / fluid_time / vaso_time: T0 后首条命中时间
      - lac3 / lac6: (T0, T0+3h] / (T0, T0+6h] 内首条乳酸值（无 → None）
      - bg_count_3h: [T0, T0+3h] 内血气检验条数
      - cvp_time: (T0, T0+6h] 内首条非空 CVP

    嵌套窗口语义：时间差 ≤1h 则 1/3/6h 窗全满足；≤3h 则 3/6h 满足。
    完成级联：1h finish=False → 3h/6h 强制 finish=False，
    级联窗 reasons[0]=H1_NOT_MET + cascade_reasons=1h 的具体原因码。
    """
    ev = ev or {}
    t0 = _naive_utc(t0)

    lab_time = _naive_utc(ev.get("lab_time"))
    abx_time = _naive_utc(ev.get("abx_time"))
    fluid_time = _naive_utc(ev.get("fluid_time"))
    vaso_time = _naive_utc(ev.get("vaso_time"))
    cvp_time = _naive_utc(ev.get("cvp_time"))
    lac3 = ev.get("lac3")
    lac6 = ev.get("lac6")
    bg_count_3h = int(ev.get("bg_count_3h") or 0)

    lab_delta = ((lab_time - t0).total_seconds() / 3600
                 if lab_time and t0 else None)
    abx_delta = ((abx_time - t0).total_seconds() / 3600
                 if abx_time and t0 else None)
    fluid_delta = ((fluid_time - t0).total_seconds() / 3600
                   if fluid_time and t0 else None)
    vaso_delta = ((vaso_time - t0).total_seconds() / 3600
                  if vaso_time and t0 else None)

    result = {}
    for n in WINDOWS:
        reasons = []

        # ① 检验（首条，嵌套窗口）
        if lab_delta is None:
            lab_ok, reasons = False, reasons + [R_EXAM_MISSING]
        elif lab_delta <= n:
            lab_ok = True
        else:
            lab_ok = False
            reasons = reasons + [R_EXAM_LATE]

        # ② 抗生素（首条，嵌套窗口）
        if abx_delta is None:
            abx_ok, reasons = False, reasons + [R_ANTIBIOTIC]
        elif abx_delta <= n:
            abx_ok = True
        else:
            abx_ok = False
            reasons = reasons + [R_AB_LATE]

        # ③ 窗口附加项
        extra_ok = True
        if n >= 3:
            # 3h 起：复方氯化钠 ≤3h（6h 窗不重复要求，见口径注释）
            if n == 3:
                if fluid_delta is None or fluid_delta > 3:
                    extra_ok = False
                    reasons = reasons + [R_FLUID]
                # 乳酸>2 → 3h 内血气 ≥2 次（复查血气）
                if lac3 is not None and lac3 > LACTATE_RECHECK_THRESHOLD \
                        and bg_count_3h < 2:
                    extra_ok = False
                    reasons = reasons + [R_RECHECK]
            if n == 6:
                # 去甲肾上腺/间羟胺 ≤6h
                if vaso_delta is None or vaso_delta > 6:
                    extra_ok = False
                    reasons = reasons + [R_VASO]
                # 乳酸>4 → T0 后 6h 内 CVP 非空
                if lac6 is not None and lac6 > LACTATE_CVP_THRESHOLD \
                        and cvp_time is None:
                    extra_ok = False
                    reasons = reasons + [R_CVP]

        finish = lab_ok and abx_ok and extra_ok
        result[f"bundle_{n}h"] = {
            "finish": finish,
            "step1": lab_ok,
            "step2": abx_ok,
            "step3": bool(extra_ok),
            "finish_path": "cg_diag_time_windows",
            "reasons": reasons,
            # 判定列映射: a1=检验(首条), b3=抗生素
            "a1": lab_ok,
            "b1": None,
            "b2": None,
            "b3": abx_ok,
            "c1": None, "c2": None, "c3": None,
            "t0": t0,
            "lab_time": lab_time if lab_ok else None,
            "lab_name": ev.get("lab_name") or "",
            "blood_gas_time": (lab_time if lab_ok and ev.get("lab_name")
                               and "血气" in str(ev.get("lab_name")) else None),
            "sputum_time": (lab_time if lab_ok and ev.get("lab_name")
                            and "细菌培养" in str(ev.get("lab_name")) else None),
            "culture_time": (lab_time if lab_ok and ev.get("lab_name")
                             and "血培养" in str(ev.get("lab_name")) else None),
            "antibiotic_time": abx_time if abx_ok else None,
            "fluid_time": fluid_time if (n == 3 and fluid_delta is not None
                                         and fluid_delta <= 3) else None,
            "vaso_time": vaso_time if (n == 6 and vaso_delta is not None
                                       and vaso_delta <= 6) else None,
            "cvp_time": cvp_time if (n == 6 and cvp_time is not None) else None,
            "lactate_initial": lac6 if lac6 is not None else lac3,
            "has_lactate_recheck": (
                None if lac3 is None
                else (bg_count_3h >= 2
                      if lac3 > LACTATE_RECHECK_THRESHOLD else True)),
        }

    # ---- 完成级联：1h 未完成 → 3h/6h 自动未完成 ----
    # 界面「为啥没完成」由两段组成：reasons[0]=H1_NOT_MET（本窗口被判未完成的
    # 直接原因），cascade_reasons=1h 的具体原因码（根因，明细判定说明里展示）。
    # 本窗口自身证据未过的原因码保留在 reasons 里，不被级联码覆盖。
    if result["bundle_1h"]["finish"] is False:
        h1_reasons = list(result["bundle_1h"]["reasons"])
        for n in (3, 6):
            w = result[f"bundle_{n}h"]
            w["finish"] = False
            w["reasons"] = ([R_CASCADE_1H]
                            + [r for r in w["reasons"] if r != R_CASCADE_1H])
            w["cascade_from"] = "1h"
            w["cascade_reasons"] = h1_reasons

    return result


# ============================================================
# 编排：分母 + 证据抓取 + 判定（与 get_bundle_data_v2 同返回形状）
# ============================================================

def get_bundle_data_cg(dept_codes: list, start_date: str, end_date: str) -> dict:
    """cg 口径主入口。返回:
    {total, h1_num, h3_num, h6_num, h1_patients, h3_patients, h6_patients,
     den_patients, old_shock_count, candidate_mode}
    """
    from db import build_exclusion_key, iter_bed_dbs

    month_start = utc_day_start(start_date)
    month_end = utc_day_end_wide(end_date)

    result = {
        "total": 0, "h1_num": 0, "h3_num": 0, "h6_num": 0,
        "h1_patients": [], "h3_patients": [], "h6_patients": [],
        "den_patients": [],
        "old_shock_count": 0, "candidate_mode": "cg",
    }

    # ---- 1. 在科记录（取窗放宽 ±90 天，月归属由最早诊断时间决定）----
    lookback = timedelta(days=DEN_STAY_LOOKBACK_DAYS)
    query: dict = {
        "status": {"$ne": "invalid"},
        "icuAdmissionTime": {"$lte": month_end + lookback},
        "$or": [
            {"icuDischargeTime": {"$gte": month_start - lookback}},
            {"icuDischargeTime": None},
            {"icuDischargeTime": {"$exists": False}},
        ],
    }
    if dept_codes:
        query["deptCode"] = {"$in": [str(c) for c in dept_codes]}

    stays: list = []
    for _db_name, db in iter_bed_dbs():
        try:
            stays = list(db.patient.find(query, {
                "_id": 1, "mrn": 1, "hisPid": 1, "patientId": 1, "name": 1,
                "hisBed": 1, "icuAdmissionTime": 1, "icuDischargeTime": 1,
                "deptCode": 1, "diagnosisHistoryList": 1,
                "clinicalDiagnosis": 1,
            }))
        except Exception as _exc:
            logger.warning("DB %s failed in get_bundle_data_cg: %s", _db_name, _exc)
            continue
        if stays:
            break

    rows = filter_cg_denominator_stays(stays, month_start, month_end)

    # ---- 2. 组装分母行（T0 = 最早诊断命中时间）----
    den_patients: list = []
    for row in rows:
        t0 = row.get("cg_diag_hit_time")
        if not isinstance(t0, datetime):
            continue
        _id = str(row.get("_id", ""))
        his_pid = str(row.get("hisPid") or "")
        event_id = his_pid or _id
        pat = {
            "_id": _id,
            "mrn": str(row.get("mrn") or ""),
            "hisPid": his_pid,
            "name": row.get("name", ""),
            "hisBed": row.get("hisBed", ""),
            "deptCode": row.get("deptCode", ""),
            "sc_pid": _id,
            "dc_pid": event_id,
            "diagnose": row.get("cg_diag_text", ""),
            "diagnosisTime": t0,
            "icuAdmissionTime": row.get("icuAdmissionTime"),
            "icuDischargeTime": row.get("icuDischargeTime"),
            "t0": t0,
            "t0_source": ("diagnosis_history_list"
                          if row.get("cg_diag_path") == "diagnosis_history_list"
                          else "icu_admission"),
            "source": ("cg_diagnosis_history_list"
                       if row.get("cg_diag_path") == "diagnosis_history_list"
                       else "cg_clinical_diagnosis"),
            "cg_diag_hit_time": t0,
            "cg_diag_path": row.get("cg_diag_path", ""),
            # 候选字段（详情页过滤/列渲染用；新口径下恒为诊断入组）
            "candidate_status": "high_probability",
            "candidate_pathways": ["diagnosis_list"],
            "clinical_confirmation_status": "confirmed",
            "is_septic_shock_candidate": True,
        }
        pat["detail_id"] = build_exclusion_key(event_id, t0)
        pat["exclusion_key"] = pat["detail_id"]
        den_patients.append(pat)

    result["den_patients"] = den_patients
    result["total"] = len(den_patients)
    result["old_shock_count"] = len(den_patients)

    if not den_patients:
        return result

    # ---- 3. 证据批量抓取 ----
    evidence = _fetch_evidence(den_patients)

    # ---- 4. 逐患者按诊断时间判窗 ----
    for pat in den_patients:
        ev = evidence.get(pat["exclusion_key"], {})
        try:
            windows = evaluate_cg_windows(pat["t0"], ev)
        except Exception as _exc:
            logger.warning("cg window eval failed for %s: %s", pat.get("mrn"), _exc)
            windows = evaluate_cg_windows(pat["t0"], {})

        pat["v3"] = _synthesize_v3(pat, windows, ev)
        if windows["bundle_1h"]["finish"]:
            result["h1_patients"].append(pat)
            result["h1_num"] += 1
        if windows["bundle_3h"]["finish"]:
            result["h3_patients"].append(pat)
            result["h3_num"] += 1
        if windows["bundle_6h"]["finish"]:
            result["h6_patients"].append(pat)
            result["h6_num"] += 1

    return result


def _fetch_evidence(den_patients: list) -> Dict[str, dict]:
    """按 exclusion_key 抓证据。单源失败只影响该源，不丢分母。

    返回 {key: {lab_time, lab_name, lab_time_field, abx_time, abx_name,
                abx_time_field, fluid_time, fluid_time_field,
                vaso_time, vaso_name, vaso_time_field,
                lactates, lac3, lac6, bg_count_3h, cvp_time, cvp_value}}
    lactates = [{time, value, source, time_field}, ...] 时间升序（T0 后 6h 内）；
    *_time_field 记录取值字段（collectTime/startTime/...），供明细数据源溯源。
    """
    from db import get_client

    ev: Dict[str, dict] = {p["exclusion_key"]: {
        "lab_time": None, "lab_name": "", "lab_time_field": None,
        "abx_time": None, "abx_name": None, "abx_time_field": None,
        "fluid_time": None, "fluid_time_field": None,
        "vaso_time": None, "vaso_name": None, "vaso_time_field": None,
        "lactates": [],          # [{time, value, source, time_field}]
        "lac3": None, "lac6": None,
        "bg_count_3h": 0,
        "cvp_time": None, "cvp_value": None,
    } for p in den_patients}
    if not den_patients:
        return ev

    t0_by_key = {p["exclusion_key"]: _naive_utc(p["t0"]) for p in den_patients}
    min_t0 = min(t for t in t0_by_key.values() if t)
    max_end = max(t for t in t0_by_key.values() if t) + timedelta(
        days=EVIDENCE_LOOKAHEAD_DAYS)

    his_map: Dict[str, list] = {}   # hisPid -> [exclusion_key]
    sc_map: Dict[str, list] = {}    # sc_pid -> [exclusion_key]
    for p in den_patients:
        key = p["exclusion_key"]
        if p.get("hisPid"):
            his_map.setdefault(str(p["hisPid"]), []).append(key)
        if p.get("sc_pid"):
            sc_map.setdefault(str(p["sc_pid"]), []).append(key)

    def _time_range(field):
        return {field: {"$gte": min_t0, "$lte": max_end}}

    # ---- VI_ICU_EXAM（检验池首条 + 3h 血气计数 + 乳酸检验时间表）----
    # 乳酸值来自 ITEM，时间经 reportID 关联回本查询命中的检验
    exam_by_report: Dict[str, tuple] = {}   # reportID -> (hisPid, eff, field, name)
    try:
        dc = get_client("DataCenter")["DataCenter"]
        time_or = [_time_range("collectTime"), _time_range("recvTime"),
                   _time_range("authTime")]
        name_re = "|".join(re.escape(k)
                           for k in (*LAB_POOL_KEYWORDS, "乳酸"))
        docs = dc.VI_ICU_EXAM.find(
            {"hisPid": {"$in": list(his_map.keys())},
             "name": {"$regex": name_re},
             "$or": time_or},
            {"hisPid": 1, "name": 1, "reportID": 1,
             "collectTime": 1, "recvTime": 1, "authTime": 1},
        )
        for doc in docs:
            eff, eff_field = _exam_eff(doc)
            if eff is None:
                continue
            name = str(doc.get("name") or "")
            rid = str(doc.get("reportID") or "")
            if rid and "乳酸" in name:
                exam_by_report.setdefault(
                    rid, (str(doc.get("hisPid") or ""), eff, eff_field, name))
            is_lab = _LAB_RE.search(name) is not None
            is_bga = _BGA_RE.search(name) is not None
            if not (is_lab or is_bga):
                continue
            for key in his_map.get(str(doc.get("hisPid") or ""), []):
                t0 = t0_by_key.get(key)
                if t0 is None or eff <= t0:
                    continue
                rec = ev[key]
                # 检验池首条（最早）
                if is_lab and (rec["lab_time"] is None or eff < rec["lab_time"]):
                    rec["lab_time"] = eff
                    rec["lab_name"] = name
                    rec["lab_time_field"] = eff_field
                # 3h 内血气条数（复查血气判据）
                if is_bga and eff <= t0 + 3 * _H:
                    rec["bg_count_3h"] += 1
    except Exception as _exc:
        logger.warning("cg VI_ICU_EXAM evidence fetch failed: %s", _exc)

    # ---- VI_ICU_EXAM_ITEM 乳酸（itemCode=11422，时间关联回检验）----
    try:
        dc = get_client("DataCenter")["DataCenter"]
        items = dc.VI_ICU_EXAM_ITEM.find(
            {"hisPid": {"$in": list(his_map.keys())},
             "itemCode": LACTATE_ITEM_CODE,
             "authTime": {"$gte": min_t0, "$lte": max_end}},
            {"hisPid": 1, "examID": 1, "reportID": 1, "result": 1,
             "authTime": 1},
        )
        for it in items:
            rid = str(it.get("reportID") or it.get("examID") or "")
            linked = exam_by_report.get(rid)
            if linked and linked[0] == str(it.get("hisPid") or ""):
                eff, lac_field = linked[1], linked[2]
                lac_src = "VI_ICU_EXAM(报告关联)"
            else:
                eff, lac_field = _naive_utc(it.get("authTime")), "authTime"
                lac_src = "VI_ICU_EXAM_ITEM"
            if eff is None:
                continue
            try:
                val = float(str(it.get("result") or "").strip())
            except (TypeError, ValueError):
                continue
            for key in his_map.get(str(it.get("hisPid") or ""), []):
                t0 = t0_by_key.get(key)
                if t0 is None or not (t0 < eff <= t0 + 6 * _H):
                    continue
                ev[key]["lactates"].append(
                    {"time": eff, "value": val,
                     "source": lac_src, "time_field": lac_field})
        for rec in ev.values():
            rec["lactates"].sort(key=lambda x: x["time"])
        # lac3 / lac6 = 各窗口内首条乳酸值（触发复查血气 / CVP 的判据）
        for key, rec in ev.items():
            t0 = t0_by_key.get(key)
            if t0 is None:
                continue
            rec["lac3"] = next((lac["value"] for lac in rec["lactates"]
                                if lac["time"] <= t0 + 3 * _H), None)
            rec["lac6"] = next((lac["value"] for lac in rec["lactates"]
                                if lac["time"] <= t0 + 6 * _H), None)
    except Exception as _exc:
        logger.warning("cg lactate evidence fetch failed: %s", _exc)

    # ---- drugExe（抗生素 / 复方氯化钠 / 升压药，首条命中）----
    try:
        sc = get_client("SmartCare")["SmartCare"]
        time_or = [_time_range("startTime"), _time_range("planStartTime"),
                   _time_range("orderTime")]
        docs = sc.drugExe.find(
            {"pid": {"$in": list(sc_map.keys())}, "$or": time_or},
            {"pid": 1, "drugList.name": 1,
             "startTime": 1, "planStartTime": 1, "orderTime": 1},
        )
        for doc in docs:
            st, st_field = _drug_start(doc)
            if st is None:
                continue
            names = [str(dl.get("name") or "")
                     for dl in (doc.get("drugList") or [])]
            is_abx = False
            abx_name = None
            is_fluid = False
            is_vaso = False
            vaso_name = None
            for name in names:
                if not name:
                    continue
                if not is_abx and _ABX_RE.search(name) \
                        and not _NON_ABX_RE.search(name):
                    is_abx, abx_name = True, name
                if not is_fluid and FLUID_KEYWORD in name:
                    is_fluid = True
                if not is_vaso and _VASO_RE.search(name):
                    is_vaso, vaso_name = True, name
            if not (is_abx or is_fluid or is_vaso):
                continue
            for key in sc_map.get(str(doc.get("pid") or ""), []):
                t0 = t0_by_key.get(key)
                if t0 is None or st <= t0:
                    continue
                rec = ev[key]
                if is_abx and (rec["abx_time"] is None or st < rec["abx_time"]):
                    rec["abx_time"] = st
                    rec["abx_name"] = abx_name
                    rec["abx_time_field"] = st_field
                if is_fluid and (rec["fluid_time"] is None
                                 or st < rec["fluid_time"]):
                    rec["fluid_time"] = st
                    rec["fluid_time_field"] = st_field
                if is_vaso and (rec["vaso_time"] is None
                                or st < rec["vaso_time"]):
                    rec["vaso_time"] = st
                    rec["vaso_name"] = vaso_name
                    rec["vaso_time_field"] = st_field
    except Exception as _exc:
        logger.warning("cg drugExe evidence fetch failed: %s", _exc)

    # ---- bedside 中心静脉压（param_cvp，T0 后 6h 内非空）----
    try:
        sc = get_client("SmartCare")["SmartCare"]
        docs = sc.bedside.find(
            {"pid": {"$in": list(sc_map.keys())},
             "code": CVP_BEDSIDE_CODE,
             "time": {"$gte": min_t0, "$lte": max_end}},
            {"pid": 1, "time": 1, "strVal": 1},
        )
        for doc in docs:
            str_val = str(doc.get("strVal") or "").strip()
            if not str_val:
                continue
            t = _naive_utc(doc.get("time"))
            if t is None:
                continue
            for key in sc_map.get(str(doc.get("pid") or ""), []):
                t0 = t0_by_key.get(key)
                if t0 is None or not (t0 < t <= t0 + 6 * _H):
                    continue
                rec = ev[key]
                if rec["cvp_time"] is None or t < rec["cvp_time"]:
                    rec["cvp_time"] = t
                    rec["cvp_value"] = str_val
    except Exception as _exc:
        logger.warning("cg CVP evidence fetch failed: %s", _exc)

    return ev


def _synthesize_v3(pat: dict, windows: dict, ev: dict) -> dict:
    """合成与 _build_v3_dict 契约兼容的 v3 dict（详情页读取）。

    evidence = 数据源溯源（2026-12 明细展示用）：每项带来源集合、命中
    名称/值、时间及取值字段（collectTime/startTime/authTime...）、以及
    相对 T0 各窗口是否命中（within），供界面排查追踪。
    """
    ev = ev or {}
    w3 = windows["bundle_3h"]
    t0 = _naive_utc(pat.get("t0"))
    lactates = ev.get("lactates") or []
    lac3, lac6 = ev.get("lac3"), ev.get("lac6")
    lac_initial = lac6 if lac6 is not None else lac3
    lac_initial_time = None
    if lac_initial is not None:
        for lac in lactates:
            if lac.get("value") == lac_initial:
                lac_initial_time = lac.get("time")
                break

    def _within(ts, hours):
        """相对 T0 的各窗口命中（时间缺失 → 全 False）。"""
        ts = _naive_utc(ts)
        if ts is None or t0 is None:
            return {f"{h}h": False for h in hours}
        d = (ts - t0).total_seconds() / 3600
        return {f"{h}h": d <= h for h in hours}

    lac0 = lactates[0] if lactates else None
    t0_src = ("patient.diagnosisHistoryList(最早命中)"
              if pat.get("cg_diag_path") == "diagnosis_history_list"
              else "patient.icuAdmissionTime(兜底)")
    evidence = {
        "t0": {"source": t0_src, "time": t0},
        "lab": {"source": "DataCenter.VI_ICU_EXAM",
                "name": ev.get("lab_name") or "",
                "time": ev.get("lab_time"),
                "time_field": ev.get("lab_time_field"),
                "within": _within(ev.get("lab_time"), (1, 3, 6))},
        "abx": {"source": "SmartCare.drugExe",
                "name": ev.get("abx_name") or "",
                "time": ev.get("abx_time"),
                "time_field": ev.get("abx_time_field"),
                "within": _within(ev.get("abx_time"), (1, 3, 6))},
        "fluid": {"source": "SmartCare.drugExe",
                  "name": FLUID_KEYWORD,
                  "time": ev.get("fluid_time"),
                  "time_field": ev.get("fluid_time_field"),
                  "within": _within(ev.get("fluid_time"), (3,))},
        "vaso": {"source": "SmartCare.drugExe",
                 "name": ev.get("vaso_name") or "",
                 "time": ev.get("vaso_time"),
                 "time_field": ev.get("vaso_time_field"),
                 "within": _within(ev.get("vaso_time"), (6,))},
        "lactate": {"source": (lac0 or {}).get("source", ""),
                    "name": ("itemCode=%s" % LACTATE_ITEM_CODE),
                    "value": (lac0 or {}).get("value"),
                    "time": (lac0 or {}).get("time"),
                    "time_field": (lac0 or {}).get("time_field"),
                    "within": _within((lac0 or {}).get("time"), (3, 6))},
        "cvp": {"source": "SmartCare.bedside(code=%s)" % CVP_BEDSIDE_CODE,
                "name": (ev.get("cvp_value") or ""),
                "time": ev.get("cvp_time"),
                "time_field": "time",
                "within": {"6h": ev.get("cvp_time") is not None}},
        "bg_count_3h": int(ev.get("bg_count_3h") or 0),
        "lac3": lac3,
        "lac6": lac6,
    }

    return {
        "t0": pat["t0"],
        "mrn": pat.get("mrn", ""),
        "sc_pid": pat.get("sc_pid", ""),
        "dc_pid": pat.get("dc_pid", ""),
        # 门控：新口径下恒为入组（诊断列表命中即分母）
        "gate": {"is_septic_shock": True, "has_infection": True,
                 "has_organ_dysfunction": True, "reason": "CG_DIAGNOSIS_LIST"},
        "is_septic_shock": True,
        # 遭遇级证据（顶层展示）
        "antibiotic_time": (ev or {}).get("abx_time"),
        "antibiotic_name": (ev or {}).get("abx_name") or "",
        "vaso_name": (ev or {}).get("vaso_name") or "",
        "vaso_start_time": (ev or {}).get("vaso_time"),
        "blood_gas_times": ([w3.get("blood_gas_time")]
                            if w3.get("blood_gas_time") else []),
        "has_lactate_recheck": w3.get("has_lactate_recheck"),
        "lactate_initial": lac_initial,
        "lactate_initial_time": lac_initial_time,
        "lactate_all": [{"value": lac.get("value"),
                         "sample_time": lac.get("time"),
                         "source": "{}.{}".format(
                             lac.get("source") or "",
                             lac.get("time_field") or "").strip(".")}
                        for lac in lactates],
        # 数据源溯源（明细展开行「数据源」卡片）
        "evidence": evidence,
        "sofa": None,
        "clinical_layer": None,
        "candidate_info": {
            "is_septic_shock_candidate": True,
            "candidate_status": "high_probability",
            "candidate_pathways": ["diagnosis_list"],
            "clinical_confirmation_status": "confirmed",
        },
        **windows,
    }
