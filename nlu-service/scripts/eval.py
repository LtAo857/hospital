from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from hospital_nlu.parser import IntentSlotParser  # noqa: E402


EVAL_PATH = ROOT / "data" / "eval.jsonl"

CATEGORY_LABELS = {
    "reg_variation": "挂号词变体",
    "date_expr": "日期表达变体",
    "fuzzy_symptom": "症状口语/模糊",
    "query_mixed": "查询/医疗问答",
    "adversarial": "对抗/边界",
}


def main() -> None:
    parser = IntentSlotParser()
    rows = load_jsonl(EVAL_PATH)

    # Overall counters
    intent_correct = 0
    slot_expected = 0
    slot_correct = 0
    bad_cases: List[Dict[str, Any]] = []

    # Per-category counters
    cat_intent_correct: Dict[str, int] = defaultdict(int)
    cat_intent_total: Dict[str, int] = defaultdict(int)
    cat_slot_correct: Dict[str, int] = defaultdict(int)
    cat_slot_total: Dict[str, int] = defaultdict(int)

    for row in rows:
        predicted = parser.parse(row["text"])
        expected = row["expected"]
        cat = row.get("category", "unknown")

        intent_ok = predicted["intent"] == expected["intent"]
        cat_intent_total[cat] += 1
        if intent_ok:
            intent_correct += 1
            cat_intent_correct[cat] += 1

        slot_errors = []
        for key, expected_value in expected.get("slots", {}).items():
            slot_expected += 1
            cat_slot_total[cat] += 1
            actual_value = predicted["slots"].get(key)
            if actual_value == expected_value:
                slot_correct += 1
                cat_slot_correct[cat] += 1
            else:
                slot_errors.append(
                    {"slot": key, "expected": expected_value, "actual": actual_value}
                )

        if not intent_ok or slot_errors:
            bad_cases.append(
                {
                    "text": row["text"],
                    "category": cat,
                    "expected": expected,
                    "predicted": {
                        "intent": predicted["intent"],
                        "slots": predicted["slots"],
                        "confidence": predicted["confidence"],
                        "source": predicted["source"],
                    },
                    "slotErrors": slot_errors,
                }
            )

    total = len(rows)
    intent_accuracy = intent_correct / total if total else 0.0
    slot_accuracy = slot_correct / slot_expected if slot_expected else 1.0

    # Build category breakdown
    categories = []
    for cat in sorted(set(r["category"] for r in rows)):
        ti = cat_intent_total[cat]
        ts = cat_slot_total[cat]
        categories.append({
            "key": cat,
            "label": CATEGORY_LABELS.get(cat, cat),
            "samples": ti,
            "intentAccuracy": round(cat_intent_correct[cat] / ti, 4) if ti else 0.0,
            "slotAccuracy": round(cat_slot_correct[cat] / ts, 4) if ts else None,
        })

    report = {
        "samples": total,
        "intentAccuracy": round(intent_accuracy, 4),
        "slotAccuracy": round(slot_accuracy, 4),
        "badCaseCount": len(bad_cases),
        "categories": categories,
        "badCases": bad_cases,
    }

    print(json.dumps(report, ensure_ascii=False, indent=2))


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


if __name__ == "__main__":
    main()
