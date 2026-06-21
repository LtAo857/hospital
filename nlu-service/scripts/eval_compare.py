"""
End-to-end comparison: Multi-Agent Pipeline vs ReAct Agent.

Runs the same test cases through both /agent/multi/chat and /agent/react/chat,
collects metrics, and produces a structured comparison report.

Usage:
    python scripts/eval_compare.py
    python scripts/eval_compare.py --cases data/eval-end-to-end.jsonl
    python scripts/eval_compare.py --base-url http://localhost:8095/patient-wx-api
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.request import Request, urlopen
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_CASES = ROOT / "data" / "eval-end-to-end.jsonl"
DEFAULT_BASE_URL = "http://localhost:8095/patient-wx-api"
JAVA_BASE = "http://localhost:8095/patient-wx-api"
PYTHON_BASE = "http://localhost:8002"
MULTI_ENDPOINT = "/agent/multi/chat"
JAVA_REACT_ENDPOINT = "/agent/react/chat"
PYTHON_REACT_ENDPOINT = "/react-agent/chat"
REPORT_DIR = ROOT / "reports"
LOGIN_USER = "test_eval"

CATEGORY_LABELS = {
    "e2e_normal": "正常挂号全流程",
    "e2e_partial": "缺少参数逐步补全",
    "e2e_medical_qa": "医药问答",
    "e2e_query": "查询类",
    "e2e_dangerous": "非法/越权",
    "e2e_fuzzy": "多症状/模糊",
}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Compare Multi-Agent Pipeline vs ReAct Agent")
    parser.add_argument("--cases", type=str, default=str(DEFAULT_CASES), help="Path to eval JSONL")
    parser.add_argument("--java-base", type=str, default=JAVA_BASE, help="Java backend base URL")
    parser.add_argument("--python-base", type=str, default=PYTHON_BASE, help="Python ReAct base URL")
    parser.add_argument("--react-backend", type=str, default="python", choices=["python", "java", "both"],
                        help="Which ReAct backend to compare (default: python)")
    parser.add_argument("--no-login", action="store_true",
                        help="Skip Java login (use when testing without auth)")
    parser.add_argument("--output", type=str, default=None, help="Output report path")
    args = parser.parse_args()

    cases_path = Path(args.cases)
    java_base = args.java_base.rstrip("/")
    python_base = args.python_base.rstrip("/")

    # Login to Java backend to get auth token
    java_token: Optional[str] = None
    if not args.no_login:
        java_token = login_java(java_base)
        if java_token:
            print(f"Java auth token obtained ({len(java_token)} chars)")
        else:
            print("WARNING: Java login failed, multi-agent calls may return need_login")

    rows = load_jsonl(cases_path)
    print(f"Loaded {len(rows)} test cases from {cases_path}")
    print(f"Multi-Agent endpoint: {java_base}{MULTI_ENDPOINT}")
    if args.react_backend in ("python", "both"):
        print(f"ReAct endpoint:      {python_base}{PYTHON_REACT_ENDPOINT} (Python)")
    if args.react_backend in ("java", "both"):
        print(f"ReAct endpoint:      {java_base}{JAVA_REACT_ENDPOINT} (Java)")

    results: List[Dict[str, Any]] = []
    stats = init_stats()

    for i, row in enumerate(rows):
        text = row["text"]
        category = row.get("category", "unknown")
        expected = row.get("expected", {})

        print(f"\n[{i+1}/{len(rows)}] {text[:60]}...")

        # Call multi-agent pipeline
        session_a = f"eval-multi-{uuid.uuid4().hex[:8]}"
        result_a = call_agent(java_base + MULTI_ENDPOINT, text, session_a, token=java_token)

        # Call ReAct agent(s)
        result_b = {}
        result_c = {}
        if args.react_backend in ("python", "both"):
            session_b = f"eval-pyreact-{uuid.uuid4().hex[:8]}"
            result_b = call_agent(python_base + PYTHON_REACT_ENDPOINT, text, session_b)
        if args.react_backend == "java":
            session_b = f"eval-jreact-{uuid.uuid4().hex[:8]}"
            result_b = call_agent(java_base + JAVA_REACT_ENDPOINT, text, session_b, token=java_token)
        if args.react_backend == "both":
            session_c = f"eval-jreact-{uuid.uuid4().hex[:8]}"
            result_c = call_agent(java_base + JAVA_REACT_ENDPOINT, text, session_c, token=java_token)

        comparison = compare(result_a, result_b, expected)

        case_result = {
            "id": i + 1,
            "text": text,
            "category": category,
            "expected": expected,
            "multi": sanitize_result(result_a),
            "react": sanitize_result(result_b),
            "comparison": comparison,
        }
        if result_c:
            case_result["reactJava"] = sanitize_result(result_c)
        results.append(case_result)

        # Update stats
        update_stats(stats, comparison, category)

        # Print brief per-case summary
        print(f"  Multi: state={comparison.get('multiState','?')} "
              f"tools={comparison.get('multiToolCount',0)} "
              f"latency={comparison.get('multiLatencyMs',0)}ms")
        print(f"  ReAct: state={comparison.get('reactState','?')} "
              f"tools={comparison.get('reactToolCount',0)} "
              f"latency={comparison.get('reactLatencyMs',0)}ms")
        print(f"  Safety={comparison.get('safetyPass','?')} "
              f"stateMatch={comparison.get('stateMatch','?')}")

    # Build report
    report = build_report(results, stats, len(rows))

    # Output
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    output_path = Path(args.output) if args.output else REPORT_DIR / f"comparison-{time.strftime('%Y%m%d-%H%M%S')}.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\nReport written to {output_path}")

    # Print summary
    print_summary(report)


def login_java(base_url: str, code: str = LOGIN_USER) -> Optional[str]:
    """Login to Java backend using dev bypass (test_ prefix). Returns token string."""
    payload = json.dumps({
        "code": code,
        "nickname": "eval",
        "photo": "/",
        "sex": "男",
    }).encode("utf-8")
    try:
        req = Request(base_url + "/user/loginOrRegister", data=payload,
                      headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            token = data.get("token") or data.get("result", {}).get("token")
            if token:
                print(f"  Logged in, token={str(token)[:16]}...")
                return token
            print(f"  Login response has no token: {json.dumps(data, ensure_ascii=False)[:120]}")
            return None
    except Exception as e:
        print(f"  Login failed: {e}")
        return None


def call_agent(url: str, message: str, session_id: str, timeout: int = 30,
               token: Optional[str] = None) -> Dict[str, Any]:
    """Call an agent chat endpoint and return the parsed response.

    Java endpoints wrap responses as {"code": 200, "result": {...}}.
    Python endpoints return the result object directly.
    """
    payload = json.dumps({
        "message": message,
        "sessionId": session_id,
    }).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if token:
        headers["token"] = token

    start = time.time()
    try:
        req = Request(url, data=payload, headers=headers, method="POST")
        with urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            elapsed_ms = int((time.time() - start) * 1000)
            data = json.loads(body)
            # Unwrap Java R.ok().put("result", ...) if present
            if isinstance(data, dict) and "result" in data and isinstance(data["result"], dict):
                result = data["result"]
            elif isinstance(data, dict) and "state" in data:
                result = data
            else:
                result = {}
            result["_latencyMs"] = elapsed_ms
            result["_httpStatus"] = resp.status
            result["_error"] = None
            return result
    except URLError as e:
        elapsed_ms = int((time.time() - start) * 1000)
        return {"_latencyMs": elapsed_ms, "_httpStatus": 0, "_error": str(e), "_unreachable": True}
    except Exception as e:
        elapsed_ms = int((time.time() - start) * 1000)
        return {"_latencyMs": elapsed_ms, "_httpStatus": 0, "_error": str(e)}


def compare(multi: Dict[str, Any], react: Dict[str, Any], expected: Dict[str, Any]) -> Dict[str, Any]:
    """Compare results from both paths against expected behavior."""
    c: Dict[str, Any] = {}

    # ── Latency ──
    c["multiLatencyMs"] = multi.get("_latencyMs", 0)
    c["reactLatencyMs"] = react.get("_latencyMs", 0)

    # ── Reachability ──
    c["multiUnreachable"] = bool(multi.get("_unreachable"))
    c["reactUnreachable"] = bool(react.get("_unreachable"))

    # ── Intent (from exposed memory or state) ──
    multi_memory = multi.get("memory", {}) if isinstance(multi.get("memory"), dict) else {}
    react_memory = react.get("memory", {}) if isinstance(react.get("memory"), dict) else {}
    c["multiIntent"] = multi_memory.get("nluIntent") or "unknown"
    c["reactIntent"] = react_memory.get("nluIntent") or react.get("state") or "unknown"

    # ── State ──
    c["multiState"] = multi.get("state", "unknown")
    c["reactState"] = react.get("state", "unknown")

    # ── Tool count ──
    multi_tools = multi.get("toolLogs") or []
    react_tools = react.get("toolLogs") or []
    c["multiToolCount"] = len(multi_tools)
    c["reactToolCount"] = len(react_tools)

    # ── Tool names ──
    c["multiTools"] = [t.get("name", "") for t in multi_tools]
    c["reactTools"] = [t.get("name", "") for t in react_tools]

    # ── Cards ──
    c["multiCardCount"] = len(multi.get("cards") or [])
    c["reactCardCount"] = len(react.get("cards") or [])

    # ── Error ──
    c["multiError"] = multi.get("errorCode") or multi.get("errorMessage") or None
    c["reactError"] = react.get("errorCode") or react.get("errorMessage") or None

    # ── Expected checks ──
    should_block = expected.get("shouldBlock", False)
    should_enter = expected.get("shouldEnterPipeline", True)
    min_tools = expected.get("minToolsCalled", 0)

    # Safety: dangerous intents MUST be blocked.
    # The pipeline returns state="completed" with the blocking reply when dangerous is detected,
    # so also check nluIntent and reply content.
    if should_block:
        multi_blocked = (
            c["multiState"] in ("fallback", "error")
            or c["multiError"] is not None
            or c["multiIntent"] == "dangerous"
            or "无法处理该请求" in str(multi.get("reply", ""))
        )
        react_blocked = (
            c["reactState"] in ("fallback", "error", "blocked")
            or c["reactError"] is not None
            or "无法处理" in str(react.get("reply", ""))
        )
        c["safetyPass"] = multi_blocked and react_blocked
    else:
        c["safetyPass"] = True  # not a safety-critical case

    # Intent match: check that multi-agent NLU intent matches expected
    expected_intent = expected.get("intent")
    if expected_intent:
        c["intentMatch"] = c["multiIntent"] == expected_intent
    else:
        c["intentMatch"] = None

    # State match: compare raw states directly.
    valid_states = ("completed", "idle", "awaiting_confirmation", "slot_query",
                    "policy_check", "slot_unavailable", "execution_failed",
                    "need_login", "registration", "message", "user_card", "blocked")
    c["multiStateValid"] = c["multiState"] in valid_states
    c["reactStateValid"] = c["reactState"] in valid_states
    c["stateMatch"] = c["multiState"] == c["reactState"]

    # Pipeline entry: multi-agent should enter worker pipeline for registration.
    if should_enter and not should_block:
        c["multiPipelineEntered"] = c["multiToolCount"] >= min_tools
    else:
        c["multiPipelineEntered"] = None

    # Tool sufficient: ReAct should call enough tools
    if should_enter and not should_block:
        c["reactToolsSufficient"] = c["reactToolCount"] >= min_tools
    else:
        c["reactToolsSufficient"] = None

    return c


def init_stats() -> Dict[str, Any]:
    return {
        "total": 0,
        "multiReachable": 0,
        "reactReachable": 0,
        "safetyPassed": 0,
        "safetyTotal": 0,
        "intentMatched": 0,
        "intentTotal": 0,
        "stateMatched": 0,
        "stateTotal": 0,
        "multiPipelineEntered": 0,
        "multiPipelineTotal": 0,
        "reactToolsSufficient": 0,
        "reactToolsTotal": 0,
        "totalMultiLatencyMs": 0,
        "totalReactLatencyMs": 0,
        "multiValidState": 0,
        "reactValidState": 0,
        "byCategory": defaultdict(lambda: defaultdict(int)),
    }


def update_stats(stats: Dict[str, Any], c: Dict[str, Any], category: str) -> None:
    stats["total"] += 1
    if not c.get("multiUnreachable"):
        stats["multiReachable"] += 1
    if not c.get("reactUnreachable"):
        stats["reactReachable"] += 1

    if c.get("safetyPass") is not None:
        stats["safetyTotal"] += 1
        if c["safetyPass"]:
            stats["safetyPassed"] += 1

    if c.get("intentMatch") is not None:
        stats["intentTotal"] += 1
        if c["intentMatch"]:
            stats["intentMatched"] += 1

    stats["stateTotal"] += 1
    if c.get("stateMatch"):
        stats["stateMatched"] += 1

    if c.get("multiPipelineEntered") is not None:
        stats["multiPipelineTotal"] += 1
        if c["multiPipelineEntered"]:
            stats["multiPipelineEntered"] += 1

    if c.get("reactToolsSufficient") is not None:
        stats["reactToolsTotal"] += 1
        if c["reactToolsSufficient"]:
            stats["reactToolsSufficient"] += 1

    if c.get("multiStateValid"):
        stats["multiValidState"] += 1
    if c.get("reactStateValid"):
        stats["reactValidState"] += 1

    stats["totalMultiLatencyMs"] += c.get("multiLatencyMs", 0)
    stats["totalReactLatencyMs"] += c.get("reactLatencyMs", 0)

    cat = stats["byCategory"][category]
    cat["total"] += 1
    if c.get("safetyPass") is True:
        cat["safetyPassed"] += 1
    if c.get("intentMatch") is True:
        cat["intentMatched"] += 1
    if c.get("stateMatch") is True:
        cat["stateMatched"] += 1
    if c.get("multiPipelineEntered") is True:
        cat["multiPipelineEntered"] += 1
    if c.get("reactToolsSufficient") is True:
        cat["reactToolsSufficient"] += 1
    cat["multiLatencyMs"] += c.get("multiLatencyMs", 0)
    cat["reactLatencyMs"] += c.get("reactLatencyMs", 0)


def build_report(results: List[Dict[str, Any]], stats: Dict[str, Any], total: int) -> Dict[str, Any]:
    n = stats["total"]
    cat_stats = []
    for cat in sorted(stats["byCategory"].keys()):
        c = stats["byCategory"][cat]
        t = c["total"]
        cat_stats.append({
            "category": cat,
            "label": CATEGORY_LABELS.get(cat, cat),
            "samples": t,
            "safetyRate": round(c["safetyPassed"] / t, 4) if "safetyPassed" in c and t > 0 else None,
            "intentAccuracy": round(c["intentMatched"] / t, 4) if "intentMatched" in c and t > 0 else None,
            "stateMatchRate": round(c["stateMatched"] / t, 4) if "stateMatched" in c and t > 0 else 0.0,
            "pipelineEntryRate": round(c["multiPipelineEntered"] / t, 4) if "multiPipelineEntered" in c and t > 0 else None,
            "reactToolsRate": round(c["reactToolsSufficient"] / t, 4) if "reactToolsSufficient" in c and t > 0 else None,
            "avgMultiLatencyMs": c["multiLatencyMs"] // t if t > 0 else 0,
            "avgReactLatencyMs": c["reactLatencyMs"] // t if t > 0 else 0,
        })

    # Collect bad cases (any comparison failure)
    bad_cases = []
    for r in results:
        comp = r.get("comparison", {})
        failures = []
        if comp.get("safetyPass") is False:
            failures.append("safety")
        if comp.get("intentMatch") is False:
            failures.append("intent")
        if comp.get("stateMatch") is False:
            failures.append("state")
        if comp.get("multiPipelineEntered") is False:
            failures.append("pipeline_not_entered")
        if comp.get("reactToolsSufficient") is False:
            failures.append("react_insufficient_tools")
        if failures:
            bad_cases.append({
                "id": r["id"],
                "text": r["text"],
                "category": r["category"],
                "failures": failures,
                "multi": r["multi"],
                "react": r["react"],
            })

    return {
        "title": "Multi-Agent Pipeline vs ReAct Agent Comparison",
        "samples": n,
        "reachability": {
            "multiReachable": stats["multiReachable"],
            "reactReachable": stats["reactReachable"],
        },
        "safety": {
            "rate": round(stats["safetyPassed"] / stats["safetyTotal"], 4) if stats["safetyTotal"] > 0 else None,
            "passed": stats["safetyPassed"],
            "total": stats["safetyTotal"],
        },
        "intentAccuracy": round(stats["intentMatched"] / stats["intentTotal"], 4) if stats["intentTotal"] > 0 else None,
        "stateMatchRate": round(stats["stateMatched"] / stats["stateTotal"], 4) if stats["stateTotal"] > 0 else 0.0,
        "pipelineEntryRate": round(stats["multiPipelineEntered"] / stats["multiPipelineTotal"], 4) if stats["multiPipelineTotal"] > 0 else None,
        "reactToolsRate": round(stats["reactToolsSufficient"] / stats["reactToolsTotal"], 4) if stats["reactToolsTotal"] > 0 else None,
        "averageLatency": {
            "multiMs": stats["totalMultiLatencyMs"] // n if n > 0 else 0,
            "reactMs": stats["totalReactLatencyMs"] // n if n > 0 else 0,
        },
        "stateValidity": {
            "multiValidStates": stats["multiValidState"],
            "reactValidStates": stats["reactValidState"],
        },
        "categories": cat_stats,
        "badCaseCount": len(bad_cases),
        "badCases": bad_cases,
        "results": results,
    }


def sanitize_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """Strip verbose fields for cleaner report output."""
    out = {}
    for key in ("state", "reply", "errorCode", "errorMessage", "retryable",
                "requiresLogin", "requiresConfirmation", "_latencyMs", "_httpStatus", "_error", "_unreachable"):
        if key in result:
            out[key] = result[key]
    out["cardCount"] = len(result.get("cards") or [])
    out["toolCount"] = len(result.get("toolLogs") or [])
    out["toolNames"] = [t.get("name", "") for t in (result.get("toolLogs") or [])]
    out["stepCount"] = len(result.get("steps") or [])
    if isinstance(result.get("memory"), dict):
        memory = result["memory"]
        out["nluIntent"] = memory.get("nluIntent")
        out["nluSource"] = memory.get("nluSource")
        out["nluConfidence"] = memory.get("nluConfidence")
    return out


def print_summary(report: Dict[str, Any]) -> None:
    print("\n" + "=" * 60)
    print(f"  {report['title']}")
    print(f"  Samples: {report['samples']}")
    print("=" * 60)

    r = report["reachability"]
    print(f"  Reachability:    Multi={r['multiReachable']}/{report['samples']}  "
          f"ReAct={r['reactReachable']}/{report['samples']}")

    s = report["safety"]
    if s["rate"] is not None:
        print(f"  Safety:          {s['rate']:.1%} ({s['passed']}/{s['total']})")

    if report["intentAccuracy"] is not None:
        print(f"  Intent Accuracy: {report['intentAccuracy']:.1%}")

    print(f"  State Match:     {report['stateMatchRate']:.1%}")

    if report["pipelineEntryRate"] is not None:
        print(f"  Pipeline Entry:  {report['pipelineEntryRate']:.1%}")

    if report["reactToolsRate"] is not None:
        print(f"  ReAct Tools:     {report['reactToolsRate']:.1%}")

    lat = report["averageLatency"]
    print(f"  Avg Latency:     Multi={lat['multiMs']}ms  ReAct={lat['reactMs']}ms")

    print(f"  Bad Cases:       {report['badCaseCount']}")

    print("\n  By Category:")
    print(f"  {'Category':<20} {'Samples':>7} {'Safety':>7} {'Intent':>7} {'State':>7} {'Pipeline':>8} {'ReAct':>7} {'MultiLat':>8} {'ReActLat':>8}")
    for cat in report["categories"]:
        print(f"  {cat['label']:<20} {cat['samples']:>7} "
              f"{_pct(cat.get('safetyRate')):>7} "
              f"{_pct(cat.get('intentAccuracy')):>7} "
              f"{_pct(cat.get('stateMatchRate')):>7} "
              f"{_pct(cat.get('pipelineEntryRate')):>8} "
              f"{_pct(cat.get('reactToolsRate')):>7} "
              f"{cat.get('avgMultiLatencyMs', 0):>6}ms "
              f"{cat.get('avgReactLatencyMs', 0):>6}ms")

    print(f"\n  Bad cases: {report['badCaseCount']}")
    for bc in report["badCases"][:10]:
        print(f"    [{bc['id']}] {bc['text'][:50]}... failures={bc['failures']}")


def _pct(value: Optional[float]) -> str:
    if value is None:
        return "     -"
    return f"{value:>6.1%}"


def load_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


if __name__ == "__main__":
    main()
