# -*- coding: utf-8 -*-
"""重建 icu_monthly_summary 中的 ICU-18 / ICU-19 汇总行 + 刷新两指标明细缓存（口径修复后必跑）。

2026-12 口径（CACHE_VERSION 49）：两指标分母改「同期在科 census」人次——
入科<=期末 且 (出科>=期初 or 未出科)，与 ICU-04/07/09/10/11 同队列；
ICU-18 再交 ICD 急性脑损伤清单命中；ICU-19 再保留「停留>48h」排除；
ICU-19 EN 事件窗下界改队列最早入科、判定补 admit 下界、上界延至期末+48h。

按 dept_code 分组逐组重建（每个 dept_code 单独调用一次 rebuild_summary），
明细缓存随 CACHE_VERSION 自动失效，本脚本按新版本重建。

用法:
    python scripts/icu18_rebuild.py            # 全部 dept_code × 全部周期
    python scripts/icu18_rebuild.py 3439       # 只重建指定 dept_code
"""
import sys, io, time
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from db import get_client, BED_DB_NAMES
from summary import rebuild_summary, SUMMARY_COLLECTION
import main as m

INDICATORS = ["ICU-18", "ICU-19"]

for db_name in BED_DB_NAMES:
    try:
        db = get_client(db_name)[db_name]
        coll = db[SUMMARY_COLLECTION]
        break
    except Exception:
        continue
else:
    print("无可用数据库")
    sys.exit(1)

rows = list(coll.find({"indicator": {"$in": INDICATORS}},
                      {"dept_code": 1, "period": 1, "indicator": 1, "_id": 0}))
print(f"现有 {'/'.join(INDICATORS)} 汇总行: {len(rows)}")

# ---- 1. 决定重建范围 ----
group_keys = sorted({r.get("dept_code") for r in rows if r.get("dept_code")})
if len(sys.argv) > 1 and sys.argv[1] != "all":
    group_keys = [k for k in group_keys if k == sys.argv[1]]
    if not group_keys:
        print(f"未找到 dept_code={sys.argv[1]} 的 {'/'.join(INDICATORS)} 行")
        sys.exit(1)

all_periods = sorted({r["period"] for r in rows})

# ---- 2. 逐组重建汇总 + 明细 ----
detail_coll = m._get_detail_cache_collection()
if detail_coll is not None:
    n = detail_coll.delete_many({"code": {"$in": INDICATORS},
                                 "cache_version": {"$ne": m.CACHE_VERSION}}).deleted_count
    print(f"清理旧版本 {'/'.join(INDICATORS)} 明细缓存 {n} 条 (当前 v{m.CACHE_VERSION})")

for key in group_keys:
    periods = sorted({r["period"] for r in rows
                      if r.get("dept_code") == key}) or all_periods
    # dept_code 是 ",".join(dept_codes) 的结果，反向 split 才能还原原始科室列表；
    # 否则整个含逗号的 key 会被当成一个"科室号"查不到任何在科记录 → 0/0。
    dept_list = key.split(",")
    print(f"\n=== 重建 dept_code = {key}  ({len(periods)} 个周期, {len(dept_list)} 个科室) ===")
    t0 = time.time()
    stats = rebuild_summary(dept_list, periods, indicators=INDICATORS)
    print(f"  汇总 耗时 {time.time() - t0:.1f}s  total={stats['total']} "
          f"success={stats['success']} failed={stats['failed']}")
    for e in stats["errors"]:
        print("  ERROR:", e)

    icu_unit = dept_list[0] if len(dept_list) == 1 else "all"
    t0 = time.time()
    dstats = m.rebuild_detail_cache(dept_list, periods, indicators=INDICATORS,
                                    icu_unit=icu_unit)
    print(f"  明细 耗时 {time.time() - t0:.1f}s  total={dstats['total']} "
          f"success={dstats['success']} failed={dstats['failed']}")
    for e in dstats["errors"]:
        print("  ERROR:", e)

# ---- 3. 回读校验 ----
print(f"\n重建后的 {'/'.join(INDICATORS)} 行:")
bad = 0
for r in sorted(coll.find({"indicator": {"$in": INDICATORS}},
                          {"dept_code": 1, "period": 1, "indicator": 1,
                           "numerator": 1, "denominator": 1, "value": 1, "_id": 0}),
                key=lambda x: (str(x.get("indicator")), str(x.get("dept_code")),
                               str(x.get("period")))):
    n, d = r.get("numerator"), r.get("denominator")
    live = round(n / d * 100, 2) if d else 0.0
    if live != r.get("value"):
        bad += 1
    key = r.get("dept_code")
    label = "3439" if key == "3439" else (key[:24] + "…" if len(str(key)) > 24 else key)
    print(f"  {r.get('indicator')} {label:<24} {r.get('period')}  "
          f"{n}/{d} = {r.get('value')}%")
print(f"\n校验: 存储值与 n/d 不一致的行 = {bad}")
