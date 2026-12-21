#!/usr/bin/env python3
"""Small, synthetic model smoke benchmark. Not a real-world quality claim."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import time
from pathlib import Path

import fabula as f


def plain_facts(issue: dict) -> dict:
    return {key:(value or {}).get("value") for key,value in issue["facts"].items()}


def evaluate(expected: list[dict], actual: list[dict]) -> dict:
    # Ordering of independently identified questions must not determine success;
    # greedily align by category, preferring exact expected name.
    remaining=list(actual)
    categories_ok=sorted(x["category"] for x in expected)==sorted(x["category"] for x in actual)
    expected_present=correct_present=extra_fields=missing_fields=wrong_fields=0
    markers_ok=True; template_ok=True; mismatches=[]
    for e in expected:
        candidates=[(i,x) for i,x in enumerate(remaining) if x["category"]==e["category"]]
        exact=[c for c in candidates if plain_facts(c[1]).get("name")==e.get("facts",{}).get("name")]
        if not candidates:
            count=len(e.get("facts",{}))
            expected_present+=count
            missing_fields+=count
            markers_ok=False; template_ok=False
            mismatches.append(f"Категория {e['category']} не найдена")
            continue
        i,a=(exact or candidates)[0]
        remaining.pop(i)
        exp=e.get("facts",{})
        act=plain_facts(a)
        for key in f.FACT_KEYS:
            ev=exp.get(key); av=act.get(key)
            if ev is not None:
                expected_present+=1
                if av==ev: correct_present+=1
                elif av is None: missing_fields+=1; mismatches.append(f"{e['category']}/{key}: не извлечено")
                else: wrong_fields+=1; mismatches.append(f"{e['category']}/{key}: ошибочное значение")
            elif av is not None:
                extra_fields+=1; mismatches.append(f"{e['category']}/{key}: лишнее значение")
        if sorted(e.get("markers",[]))!=sorted(m["value"] for m in a["markers"]):
            markers_ok=False; mismatches.append(f"{e['category']}: метки отличаются")
        if bool(a.get("fabula"))!=e.get("has_fabula",True):
            template_ok=False; mismatches.append(f"{e['category']}: состояние фабулы отличается")
    if remaining:
        extra_fields+=sum(v is not None for x in remaining for v in plain_facts(x).values())
        mismatches.append("Лишние вопросы")
    passed=categories_ok and markers_ok and template_ok and expected_present==correct_present and not extra_fields
    return {"passed":passed,"categories_ok":categories_ok,"markers_ok":markers_ok,"template_ok":template_ok,
            "expected_present_fields":expected_present,"correct_present_fields":correct_present,
            "extra_fields":extra_fields,"missing_fields":missing_fields,"wrong_fields":wrong_fields,"mismatches":mismatches}


def main():
    p=argparse.ArgumentParser(description="Сравнить локальную модель с эталонами на синтетических обращениях.")
    p.add_argument("--model",choices=f.MODELS,default=f.MODEL)
    p.add_argument("--ctx",type=int,choices=(4096,8192),default=4096)
    p.add_argument("--limit",type=int,help="Прогнать только первые N случаев.")
    p.add_argument("--holdout",action="store_true",help="Дополнительные 10 синтетических случаев (новые формулировки).")
    p.add_argument("--timeout",type=int,default=240)
    p.add_argument("--out",type=Path,default=Path("benchmarks"))
    a=p.parse_args()
    if a.limit is not None and a.limit<1: p.error("--limit должен быть положительным")
    dataset="benchmark_holdout.json" if a.holdout else "benchmark_cases.json"
    cases=json.loads((f.ROOT/"examples"/dataset).read_text(encoding="utf-8"))
    if a.limit is not None: cases=cases[:a.limit]
    try:
        f.check_model(a.model)
    except f.PilotError as ex:
        print(ex)
        return 2
    reports=[]; durations=[]
    for i,case in enumerate(cases,1):
        print(f"[{i}/{len(cases)}] {case['id']}",flush=True)
        started=time.perf_counter()
        try:
            report=f.analyze(f.SourceText(case["text"],["synthetic"],[],None),model=a.model,
                             ctx=a.ctx,timeout=a.timeout,keep_alive="5m",capture_raw=True)
            result=evaluate(case["expected"],report["issues"])
            seconds=round(time.perf_counter()-started,2)
            durations.append(seconds)
            reports.append({"id":case["id"],"seconds":seconds,"evaluation":result,
                            "expected":case["expected"],"report":report})
            print(("  OK" if result["passed"] else "  ПРОВЕРИТЬ")+"; "+str(seconds)+" с",flush=True)
        except f.PilotError as ex:
            reports.append({"id":case["id"],"error":str(ex),"evaluation":{"passed":False}})
            print(f"  Ошибка: {ex}",flush=True)
    total=len(cases)
    evaluated=[r["evaluation"] for r in reports if "error" not in r]
    fields=sum(e["expected_present_fields"] for e in evaluated)
    correct=sum(e["correct_present_fields"] for e in evaluated)
    passed=sum(e["passed"] for e in evaluated)
    summary={"model_nonempty_fact_fields":sum(r.get("report",{}).get("stats",{}).get("model_nonempty_fact_fields",0) for r in reports),
             "python_derived_fields":sum(len(i.get("derived_fields",[])) for r in reports for i in r.get("report",{}).get("issues",[])),
             "cases":total,"completed":len(evaluated),"exact_passes":passed,
             "category_matches":sum(e["categories_ok"] for e in evaluated),
             "marker_matches":sum(e["markers_ok"] for e in evaluated),
             "correct_known_fields":correct,"known_fields_in_completed":fields,
             "extra_fields":sum(e["extra_fields"] for e in evaluated),
             "wrong_fields":sum(e["wrong_fields"] for e in evaluated),
             "median_seconds_completed":round(statistics.median(durations),2) if durations else None,
             "model":a.model,"pilot_version":f.PILOT_VERSION,"dataset":dataset,"scope":"Синтетический smoke test; не оценка точности на реальных документах."}
    a.out.mkdir(parents=True,exist_ok=True)
    target=a.out/(("benchmark_holdout_" if a.holdout else "benchmark_")+dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    target.write_text(json.dumps({"summary":summary,"cases":reports},ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary,ensure_ascii=False,indent=2))
    print("Отчет:",target.resolve())
    print(f"После теста модель можно выгрузить: ollama stop {a.model}")
    return 0 if passed==total else 3


if __name__=="__main__":
    raise SystemExit(main())
