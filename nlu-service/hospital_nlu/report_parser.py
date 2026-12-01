"""
检验报告单识别：OCR + VL 结构化 + LLM 临床推理。

流程：
  1. 接收 base64 图片
  2. 调 qwen-vl-plus 提取结构化检验指标
  3. 异常组合规则匹配 → 快速模式识别
  4. 调 qwen-plus（文本）做临床推理 → 可能的临床意义 + 就诊科室
  5. 返回结构化解读结果
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.request
from typing import Any, Dict, List, Optional

# ── VL 配置 ──

VL_CONFIG = {
    "base_url": os.getenv("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"),
    "api_key": os.getenv("DASHSCOPE_API_KEY", ""),
    "model": os.getenv("DASHSCOPE_VL_MODEL", "qwen-vl-plus"),
    "temperature": 0.1,
    "timeout": 30,
}

# 临床推理 LLM 配置（DeepSeek，纯文本）
LLM_CONFIG = {
    "base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1/chat/completions"),
    "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
    "model": os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
    "temperature": 0.1,
    "timeout": 15,
}

# ── VL 提取 Prompt ──

EXTRACT_PROMPT = """你是一个检验报告数据提取助手。请从这张检验报告单图片中，提取所有检验指标，返回严格的 JSON 格式。

要求：
1. 提取每个检验项目的：项目名(item)、结果值(value 数字)、单位(unit)、参考范围(refRange)、是否异常(abnormal true/false)、异常方向(direction: "high"/"low"/空字符串)
2. 如果图片中有患者姓名、性别、年龄等基本信息，也提取出来放在 patient 字段
3. 如果图片中有检验日期、报告日期，放在 reportDate 字段
4. 如果某个字段看不清或不存在，用空字符串""
5. value 必须是数字，如果是 "<0.1" 这种格式，提取为 0.1
6. 只返回 JSON，不要任何其他文字

返回格式：
{
  "patient": {"name": "", "gender": "", "age": ""},
  "reportDate": "",
  "reportType": "血常规/尿常规/生化/其他",
  "indicators": [
    {"item": "项目名", "value": 12.5, "unit": "单位", "refRange": "参考范围", "abnormal": true, "direction": "high"}
  ]
}"""


def analyze_report(image_base64: str) -> Dict[str, Any]:
    """分析检验报告单，返回结构化解读结果。"""
    start_time = time.time()
    result: Dict[str, Any] = {
        "success": False,
        "indicators": [],
        "abnormalCount": 0,
        "interpretation": "",
        "possibleConditions": [],
        "suggestedDepartments": [],
        "disclaimer": "本解读由 AI 生成，仅供参考，不构成医疗建议。请携带报告单到医院就诊。",
        "_latencyMs": 0,
    }

    # 1. VL 提取结构化指标
    vl_result = _call_vl_extract(image_base64)
    if vl_result is None:
        result["interpretation"] = "报告单识别失败，请确保图片清晰、光照均匀，重新拍照上传。"
        result["_latencyMs"] = int((time.time() - start_time) * 1000)
        return result

    indicators = vl_result.get("indicators", [])
    patient = vl_result.get("patient", {})
    report_type = vl_result.get("reportType", "")
    report_date = vl_result.get("reportDate", "")

    result["indicators"] = indicators
    result["patient"] = patient
    result["reportType"] = report_type
    result["reportDate"] = report_date

    abnormal_indicators = [i for i in indicators if i.get("abnormal")]
    result["abnormalCount"] = len(abnormal_indicators)

    if not abnormal_indicators:
        result["success"] = True
        if len(indicators) == 0:
            result["interpretation"] = "未识别到检验指标。请确认上传的是检验报告单图片（血常规/尿常规/生化等），而非影像学报告或处方单。"
        else:
            result["interpretation"] = f"共识别 {len(indicators)} 项指标，均在参考范围内，未见明显异常。"
        result["_latencyMs"] = int((time.time() - start_time) * 1000)
        return result

    # 2. 异常组合规则匹配（快速模式识别）
    result["comboInsight"] = _analyze_abnormal_pattern(abnormal_indicators)

    # 3. LLM 临床推理（替代 Neo4j CONTAINS 粗匹配）
    llm_result = _llm_clinical_reasoning(abnormal_indicators, result.get("comboInsight"))
    if llm_result:
        result["possibleConditions"] = llm_result.get("conditions", [])
        result["suggestedDepartments"] = llm_result.get("departments", [])

    # 4. LLM 降级时用组合规则兜底科室
    if not result["suggestedDepartments"] and result["comboInsight"]:
        result["suggestedDepartments"] = _fallback_departments(result["comboInsight"])

    # 6. 生成解读文本
    parts = []
    parts.append(f"识别到 {len(indicators)} 项检验指标，其中 {len(abnormal_indicators)} 项异常：")
    for ind in abnormal_indicators[:8]:
        d = ind.get("direction", "")
        arrow = {"high": "↑", "low": "↓"}.get(d, "")
        parts.append(f"  · {ind['item']}：{ind['value']} {ind.get('unit','')}（参考 {ind.get('refRange','')}）{arrow}")
    if len(abnormal_indicators) > 8:
        parts.append(f"  ... 共 {len(abnormal_indicators)} 项异常")

    if result["comboInsight"]:
        parts.append(f"\n异常组合分析：{result['comboInsight']}")

    if result["possibleConditions"]:
        names = [c["name"] for c in result["possibleConditions"][:3]]
        parts.append(f"\n可能的临床意义（多指标交叉匹配）：{'、'.join(names)}")
    else:
        parts.append("\n提示：单一指标异常需结合临床症状和完整报告（含绝对值）综合判断，不建议单独解读。")

    if result["suggestedDepartments"]:
        dept_names = [d["name"] for d in result["suggestedDepartments"][:5]]
        parts.append(f"建议就诊科室：{'、'.join(dept_names)}")

    parts.append(f"\n{result['disclaimer']}")
    result["interpretation"] = "\n".join(parts)
    result["success"] = True
    result["_latencyMs"] = int((time.time() - start_time) * 1000)
    return result


def _call_vl_extract(image_base64: str) -> Optional[Dict[str, Any]]:
    """调用 qwen-vl-plus 提取检验指标。"""
    if not VL_CONFIG.get("api_key"):
        return None
    # Strip data URL prefix if present
    if image_base64.startswith("data:"):
        image_base64 = image_base64.split(",", 1)[1]

    body = {
        "model": VL_CONFIG["model"],
        "temperature": VL_CONFIG["temperature"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"},
                    },
                    {"type": "text", "text": EXTRACT_PROMPT},
                ],
            }
        ],
    }

    req = urllib.request.Request(
        VL_CONFIG["base_url"],
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {VL_CONFIG['api_key']}",
            "Content-Type": "application/json",
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=VL_CONFIG["timeout"])
        raw = json.loads(resp.read().decode("utf-8"))
        content = raw.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content:
            return None
        content = content.strip()
        start = content.find("{")
        end = content.rfind("}")
        if start >= 0 and end > start:
            content = content[start:end + 1]
        return json.loads(content)
    except Exception as e:
        import sys
        print(f"[report] VL extract error: {e}", file=sys.stderr)
        return None


def _get_neo4j():
    """延迟获取 Neo4j 管理器。"""
    try:
        from hospital_nlu.neo4j import Neo4jManager
        mgr = Neo4jManager()
        if mgr.get_driver() is not None:
            return mgr
    except Exception:
        pass
    return None


def _search_diseases_by_indicator(neo4j, indicator_name: str) -> List[str]:
    """根据检验指标名在 Neo4j Disease.check 字段中搜索关联疾病。"""
    driver = neo4j.get_driver()
    if driver is None:
        return []
    candidates = [indicator_name]
    stripped = _strip_indicator_suffix(indicator_name)
    if stripped != indicator_name:
        candidates.append(stripped)
    try:
        with driver.session() as session:
            for name in candidates:
                result = session.run(
                    "MATCH (d:Disease) WHERE d.check CONTAINS $indicator "
                    "RETURN d.name AS name LIMIT 5",
                    indicator=name,
                )
                diseases = [r["name"] for r in result]
                if diseases:
                    return diseases
            return []
    except Exception:
        return []


def _find_department_for_disease(neo4j, disease_name: str) -> List[Dict[str, Any]]:
    """根据疾病名查找对应的就诊科室。"""
    driver = neo4j.get_driver()
    if driver is None:
        return []
    try:
        with driver.session() as session:
            cypher = (
                "MATCH (d:Disease {name: $name})-[:BELONGS_TO]->(dept:Department) "
                "RETURN dept.name AS name LIMIT 3"
            )
            result = session.run(cypher, name=disease_name)
            return [{"name": r["name"]} for r in result]
    except Exception:
        return []


# ── LLM 临床推理 ──

_LLM_INTERPRET_PROMPT = """你是临床检验解读助手。根据以下异常检验指标，给出最可能的临床意义和就诊建议。

要求：
1. 只列出临床常见病、多发病，禁止罕见病
2. 标注每项关联度（强/中/弱）
3. 区分细菌性/病毒性/代谢性/其他
4. 不能仅凭单一指标下结论，优先考虑指标组合
5. 科室建议按优先级排序，最多3个
6. 只返回 JSON，不要任何其他文字

返回格式：
{
  "conditions": [
    {"name": "疾病名", "relevance": "强/中/弱", "rationale": "一句临床依据"}
  ],
  "departments": [
    {"name": "科室名", "reason": "就诊理由"}
  ]
}"""


def _llm_clinical_reasoning(abnormal_indicators: List[Dict], combo_insight: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """调用 qwen-plus（文本模型）做临床推理，返回 conditions + departments。"""
    if not LLM_CONFIG.get("api_key"):
        return None
    indicator_lines = []
    for ind in abnormal_indicators:
        d = ind.get("direction", "")
        arrow = {"high": "↑", "low": "↓"}.get(d, "")
        indicator_lines.append(
            f"  - {ind['item']}: {ind['value']} {ind.get('unit', '')}（参考 {ind.get('refRange', '')}）{arrow}"
        )
    indicator_text = "\n".join(indicator_lines)
    combo_hint = f"\n已知模式提示：{combo_insight}" if combo_insight else ""

    user_msg = f"异常检验指标：\n{indicator_text}{combo_hint}"

    body = {
        "model": LLM_CONFIG["model"],
        "temperature": LLM_CONFIG["temperature"],
        "messages": [
            {"role": "system", "content": _LLM_INTERPRET_PROMPT},
            {"role": "user", "content": user_msg},
        ],
    }

    try:
        req = urllib.request.Request(
            LLM_CONFIG["base_url"],
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {LLM_CONFIG['api_key']}",
                "Content-Type": "application/json",
            },
        )
        resp = urllib.request.urlopen(req, timeout=15)
        raw = json.loads(resp.read().decode("utf-8"))
        content = raw.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content:
            return None
        content = content.strip()
        start = content.find("{")
        end = content.rfind("}")
        if start >= 0 and end > start:
            content = content[start:end + 1]
        return json.loads(content)
    except Exception as e:
        import sys
        print(f"[report] LLM clinical reasoning error: {e}", file=sys.stderr)
        return None


def _fallback_departments(combo_insight: str) -> List[Dict[str, Any]]:
    """LLM 不可用时的科室兜底。"""
    mapping = [
        ("病毒", [{"name": "呼吸内科", "reason": "病毒感染常见就诊科室"},
                  {"name": "全科医学科", "reason": "综合评估"}]),
        ("细菌", [{"name": "呼吸内科", "reason": "细菌感染常见就诊科室"},
                  {"name": "感染科", "reason": "感染性疾病专科"}]),
        ("肝", [{"name": "消化内科", "reason": "肝脏疾病专科"}]),
        ("肾", [{"name": "肾内科", "reason": "肾脏疾病专科"}]),
        ("血糖", [{"name": "内分泌科", "reason": "血糖异常专科"}]),
        ("糖尿病", [{"name": "内分泌科", "reason": "糖尿病专科"}]),
        ("血脂", [{"name": "心内科", "reason": "血脂异常心血管评估"}]),
        ("心血管", [{"name": "心内科", "reason": "心血管疾病专科"}]),
    ]
    for keyword, depts in mapping:
        if keyword in combo_insight:
            return depts
    return [{"name": "全科医学科", "reason": "请携带报告单综合评估"}]


# ── 异常组合推理（纯规则，不调 LLM）──

COMBO_RULES = [
    # (items_list, direction_map_or_uniform, insight_text)
    # direction_map_or_uniform can be:
    #   - a dict: {"item_name": "high"/"low"} for per-item directions
    #   - a string "high" or "low": all items must have that direction
    (
        ["白细胞计数", "中性粒细胞", "C反应蛋白"],
        "high",
        "三项炎症指标同时升高，提示细菌感染可能性较大",
    ),
    (
        ["白细胞计数", "红细胞计数", "血小板计数"],
        "low",
        "全血细胞减少（三系减少），需排查再生障碍性贫血或骨髓抑制",
    ),
    (
        ["谷丙转氨酶", "谷草转氨酶"],
        "high",
        "转氨酶升高，提示肝细胞损伤，建议进一步查肝功能",
    ),
    (
        ["肌酐", "尿素氮"],
        "high",
        "肾功能指标升高，提示肾功能减退，建议肾内科就诊",
    ),
    (
        ["空腹血糖", "糖化血红蛋白"],
        "high",
        "血糖指标升高，需排查糖尿病，建议内分泌科就诊",
    ),
    (
        ["总胆固醇", "低密度脂蛋白"],
        "high",
        "血脂异常，增加心血管疾病风险，建议心内科评估",
    ),
    (
        ["中性粒细胞", "淋巴细胞"],
        {"中性粒细胞": "low", "淋巴细胞": "high"},
        "中性粒细胞降低伴淋巴细胞升高，符合典型病毒感染血象特征（如普通感冒、流感、病毒性支气管炎等）。注意：需结合绝对值与临床症状综合判断，AI 解读不能替代医生面诊",
    ),
    (
        ["中性粒细胞", "白细胞计数"],
        "high",
        "中性粒细胞与白细胞同时升高，提示细菌感染可能性较大（如急性化脓性扁桃体炎、肺炎、阑尾炎等），建议结合临床症状就医",
    ),
]

# Indicator name suffixes to strip for fuzzy matching in rules and Neo4j queries
_INDICATOR_SUFFIXES = ["比率", "百分比", "计数", "绝对值", "浓度", "定量", "测定"]


def _strip_indicator_suffix(name: str) -> str:
    """Strip common suffixes to get the base indicator name."""
    for suffix in _INDICATOR_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def _analyze_abnormal_pattern(abnormal_indicators: List[Dict]) -> Optional[str]:
    """根据异常指标组合匹配已知模式（支持后缀模糊匹配和混合方向）。"""
    # Build lookup: exact name and stripped name → direction
    dir_lookup: Dict[str, str] = {}
    items_exact = set()
    items_stripped = set()
    for i in abnormal_indicators:
        d = i.get("direction", "")
        dir_lookup[i["item"]] = d
        items_exact.add(i["item"])
        s = _strip_indicator_suffix(i["item"])
        items_stripped.add(s)
        if s not in dir_lookup:
            dir_lookup[s] = d

    items_all = items_exact | items_stripped

    for pattern_items, dir_spec, insight in COMBO_RULES:
        if not set(pattern_items).issubset(items_all):
            continue
        if isinstance(dir_spec, dict):
            # Per-item direction map
            if all(dir_lookup.get(item) == expected for item, expected in dir_spec.items()):
                return insight
        else:
            # Uniform direction
            if all(dir_lookup.get(item) == dir_spec for item in pattern_items):
                return insight
    return None
