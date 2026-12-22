# يقارن محرك sheet_engine بنتائج ملف Excel المعتمد (حالات عشوائية محسوبة بـ LibreOffice)
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sheet_engine import calc_sheet, derive_inputs, merge_violation_map, violations_summary  # noqa: E402

GOLDEN = json.loads((Path(__file__).parent / "sheet_golden.json").read_text(encoding="utf-8"))


def close(a, b):
    if a in (None, "") or b in (None, ""):
        return (a in (None, "")) and (b in (None, ""))
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def test_matches_excel():
    for ci, case in enumerate(GOLDEN):
        res = calc_sheet(case["params"], case["turnover"], case["rows"])
        assert close(res["pool"], case["expected_pool"]), ci
        assert close(res["pool_weights"], case["expected_pool_w"]), ci
        for ri, (row, exp) in enumerate(zip(res["rows"], case["expected"])):
            for k in ("c", "e", "g", "i", "q", "r", "s", "t", "u"):
                assert close(row[k], exp[k]), (ci, ri, k, row[k], exp[k])
            assert row["status"] == (exp["status"] or ""), (ci, ri, row["status"], exp["status"])
        for k, v in case["expected_totals"].items():
            assert close(res["totals"][k], v), (ci, k, res["totals"][k], v)


def test_violations_summary():
    s = violations_summary([{"employee_id": "a", "counts": {"late": 2, "phone": 1}},
                            {"employee_id": "b", "counts": {"smoking": 1}},
                            {"employee_id": "c", "counts": {}}])
    assert s["total"] == 4 and s["employees_with"] == 2 and s["expected_alerts"] == 1
    assert {t["code"]: t["count"] for t in s["by_type"]}["late"] == 2


def test_violations_feed_sheet():
    vm = merge_violation_map({"phone": "none"})
    d = derive_inputs(vm, {"late": 2, "absence": 1, "ppe": 1, "phone": 5})
    assert d["days"] == 3 and d["hygiene"] == 0.0 and d["respect"] == "نعم"
    assert derive_inputs(vm, {"verbal_violence": 1})["respect"] == "لا"
    clean = derive_inputs(vm, {})
    assert clean["days"] == 0 and clean["hygiene"] == 1.0 and clean["respect"] == "نعم"
    row = {"name": "x", "perf_type": "pool", "post_weight": 1, "hygiene": d["hygiene"], "respect": d["respect"], "days": d["days"], "losses": None}
    q = calc_sheet(None, 1000000, [row])["rows"][0]["q"]
    assert abs(q - (0 + 0.04 + 0.08 * (1 - 3 / 4)) / (0.06 + 0.04 + 0.08)) < 1e-9


def test_commission_threshold_tiers_and_pool_threshold():
    import pytest
    from sheet_engine import calc_sheet, merge_params
    types = [{"id": "agent", "label": "عون", "kind": "rate", "rate": 0.002, "share": 0.4, "threshold": 6_000_000, "rate2": 0.003, "tier_cap": 20_000_000, "base_label": "المحصَّل", "unit": "دج"},
             {"id": "piece", "label": "قطعة", "kind": "rate", "rate": 20, "share": 0.4, "threshold": 100, "base_label": "قطع", "unit": "قطعة"},
             {"id": "pool", "label": "عامل", "kind": "pool"}]
    base = {"hygiene": 1, "respect": "نعم", "losses": 0, "days": 0}
    emps = [{"id": "a", **base, "perf_type": "agent", "base": 36_000_000},       # فوق العتبة 30 م: 0.2%×20م + 0.3%×10م = 70,000
            {"id": "b", **base, "perf_type": "agent", "base": 5_000_000},        # دون العتبة: صفر
            {"id": "c", **base, "perf_type": "piece", "base": 130},              # (130-100)×20 = 600
            {"id": "d", **base, "perf_type": "pool", "post_weight": 1},
            {"id": "e", **base, "perf_type": "pool", "post_weight": 1}]
    res = calc_sheet({"commission_types": types, "pool_rate": 0.003, "pool_threshold": 18_000_000}, 24_000_000, emps)
    rows = {r["id"]: r for r in res["rows"]}
    assert rows["a"]["s"] == pytest.approx(70_000) and rows["b"]["s"] == 0 and rows["c"]["s"] == pytest.approx(600)
    assert res["pool"] == pytest.approx(18_000)                                   # 0.3% × (24م − 18م)
    assert rows["d"]["s"] == pytest.approx(9_000) and rows["b"]["status"] == "دون العتبة"
    # دون عتبة الفرع لا مجمَّع
    assert calc_sheet({"pool_rate": 0.003, "pool_threshold": 18_000_000}, 10_000_000, emps)["pool"] == 0
    assert merge_params({})["pool_threshold"] == 0
