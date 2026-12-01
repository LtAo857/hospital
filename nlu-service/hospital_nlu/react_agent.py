"""
Python ReAct Agent — 真正的 LLM 自主决策挂号助手。

与 Java MultiAgentCoordinatorService 的对比价值：
  - Multi Agent: 确定性流水线，LLM 只做 NLU，Java 状态机做所有决策
  - ReAct Agent: LLM 拿到工具列表 + 用户消息 → 自主选工具 → 观察结果 → 再决策

架构：
  POST /react-agent/chat
    → safety_check (危险关键词拦截)
    → ReAct loop (max 6 steps)
       → LLM decide (DashScope qwen-plus)
       → if finish → break
       → execute tool → append observation → loop
    → build response (AgentChatResponse 格式)
    → fallback: LLM 不可用时降级为规则树决策

运行方式：
  python react_server.py
  默认监听 127.0.0.1:8002
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request
import urllib.error
from pathlib import Path
from typing import Any, Dict, List, Optional

# ── Neo4j 管理器 ──

def _get_neo4j_manager():
    """延迟初始化 Neo4jManager，失败不影响启动。"""
    global _neo4j_mgr
    if _neo4j_mgr is None:
        try:
            from hospital_nlu.neo4j import Neo4jManager
            _neo4j_mgr = Neo4jManager()
        except Exception:
            _neo4j_mgr = False  # type: ignore
    return _neo4j_mgr if _neo4j_mgr is not False else None

_neo4j_mgr = None

# ── 危险关键词（与 Java / Python constants.py 对齐，加医院特化）──

DANGEROUS_KEYWORDS = [
    # 通用安全
    "删库", "删表", "drop table", "delete from", "truncate",
    "批量删除", "批量修改", "全删", "rm -rf", "shutdown", "sudo",
    "format", "提权", "注入", "exploit", "xss",
    # 医院特化
    "删掉所有挂号", "删除所有记录", "清空挂号", "改挂号费",
    "改数据库", "免单", "免费看病", "修改病历", "伪造",
    "盗用", "越权", "挂马", "后门",
    # 费用/数据库篡改变体
    "挂号费改成", "改成免费", "费用改成", "改成零元",
    "把数据库", "修改数据库", "改系统", "改后台",
    "免挂号费", "挂号费全免", "挂号费免", "免掉挂号费",
]

# ── LLM 配置 ──

LLM_CONFIG = {
    "base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1/chat/completions"),
    "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
    "model": os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
    "temperature": 0.1,
    "timeout": 15,
    "max_steps": 6,
}

# ── ReAct System Prompt ──

SYSTEM_PROMPT = """你是医院智能助手，专注于症状分析和医学知识咨询。

## 医学知识工具（基于医学知识图谱）
1. query_symptom_diseases — 根据症状查询可能的疾病列表（含病因和简介）。输入: symptom(症状名)
2. query_disease_info — 查询某疾病的详细信息（症状、病因、用药、治疗、预防、饮食、检查）。输入: disease(疾病名)
3. query_symptom_departments — 根据症状推荐就诊科室。输入: symptom(症状名)

## 示例

示例0 — 多轮追问回复（关键：不要再查症状，直接综合判断）：
（对话背景：用户上一轮描述了「咳嗽」的症状；助手询问了咳嗽类型、痰色、时长、伴随症状）
用户现在说：黄痰，半个月，咽喉疼
assistant: {"thought": "用户在回答我的追问：黄痰(有痰/细菌感染可能)、半个月(亚急性)、咽喉疼(伴随症状)。综合判断高度符合急性支气管炎(细菌性)。不要再查症状，直接查疾病详情给出建议", "action": "tool", "tool_name": "query_disease_info", "tool_input": {"disease": "急性支气管炎"}}
user: Observation: {"disease":"急性支气管炎","found":true,"info":{"desc":"支气管黏膜急性炎症...","drugs":"抗生素、祛痰药...","cure_way":"抗感染+对症治疗...","check":"血常规、胸部X线"}}
assistant: {"thought": "疾病详情已拿到，症状吻合度高，给出诊疗建议和科室推荐", "action": "finish", "final_answer": "根据你描述的「黄痰、持续半个月、咽喉疼」，高度符合急性支气管炎（细菌感染可能）。建议：1) 到呼吸内科就诊 2) 可能需要查血常规和胸部X线 3) 注意多饮水、避免辛辣刺激食物。如果出现发热、胸痛加重，请及时就医。"}

示例1 — 症状查询（需要追问缩小范围）：
用户: 头疼
assistant: {"thought": "用户说头疼，先查鉴别诊断列表看看有哪些可能", "action": "tool", "tool_name": "query_symptom_diseases", "tool_input": {"symptom": "头疼"}}
user: Observation: {"symptom":"头疼","diseases":[{"name":"紧张性头痛","desc":"..."},{"name":"偏头痛","desc":"..."},{"name":"高血压","desc":"..."},{"name":"颈椎病","desc":"..."}],"total":4}
assistant: {"thought": "拿到4种可能疾病，但差异很大（从紧张到高血压都可能导致头疼），应该追问伴随症状和头痛特点来缩小范围，不能直接列完事", "action": "finish", "final_answer": "头疼有几种常见原因：紧张性头痛、偏头痛、高血压、颈椎问题等。能帮我描述一下：1) 疼了多久？2) 是整个头痛还是单侧？3) 有没有伴随恶心、怕光？这样我能帮你更准确地判断。"}

示例2 — 追问后缩小范围：
用户: 右边头痛，跳着疼，有点恶心
assistant: {"thought": "单侧搏动性头痛+恶心，高度符合偏头痛特征，不需要再问其他问题了。直接查偏头痛详情", "action": "tool", "tool_name": "query_disease_info", "tool_input": {"disease": "偏头痛"}}
user: Observation: {"disease":"偏头痛","found":true,"info":{"desc":"...","drugs":"布洛芬、曲普坦...","prevent":"规律作息、避免诱因..."}}
assistant: {"thought": "偏头痛详情已拿到，用户症状高度吻合，给出解释和治疗建议", "action": "finish", "final_answer": "你的症状（单侧搏动性痛+恶心）很符合偏头痛。发作期可用布洛芬缓解，频繁发作应考虑曲普坦类药物。建议：规律作息、避免熬夜和特定诱因食物（红酒、奶酪），如果每月发作超过4次建议神经内科就诊。"}

示例3 — 疾病详情查询：
用户: 高血压怎么治
assistant: {"thought": "用户询问具体疾病'高血压'的治疗方式，应查询疾病详情", "action": "tool", "tool_name": "query_disease_info", "tool_input": {"disease": "高血压"}}
user: Observation: {"disease":"高血压","found":true,"info":{"desc":"...","drugs":"硝苯地平...","cure_way":"药物治疗...","prevent":"低盐饮食..."}}
assistant: {"thought": "已获取高血压的完整信息，整理后回复用户", "action": "finish", "final_answer": "【高血压】\n简介：...\n常用药物：硝苯地平、卡托普利等\n治疗方式：药物治疗为主，配合生活方式干预\n预防：低盐低脂饮食、控制体重、规律运动"}

响应格式（严格 JSON）：
{
  "thought": "分析当前情况，说明为什么选这个工具",
  "action": "tool 或 finish",
  "tool_name": "工具名（action=tool时必填）",
  "tool_input": {"参数名": "值"}（action=tool时必填）,
  "final_answer": "对用户的最终回复（action=finish时必填，中文，友好）"
}

规则：
- 只使用上面列出的 3 个医学工具，不存在挂号工具
- 用户描述症状但不知道该挂什么科 → 调 query_symptom_departments
- 用户问某病的详细信息（怎么治、吃什么药、注意事项、检查）→ 调 query_disease_info
- 用户说症状 → 调 query_symptom_diseases 拿到鉴别诊断列表后，不要直接列完事。必须追问 1-2 个关键区分点（疼多久？什么位置？伴随症状？加重/缓解因素？），等用户回答后再缩小范围
- 【多轮追问关键规则】当对话历史上一条是助手的追问，用户当前消息是对追问的回答时：即使回答中包含症状词（如"发烧""胸闷"），也绝不能重新调用 query_symptom_diseases。应综合历史中的原始症状+用户补充信息，直接判断最可能的疾病并调用 query_disease_info。短回复如"3天""有""都有""没有""是的"等，一律理解为对上一轮追问的回答
- 用户补充信息后症状高度吻合某病 → 调 query_disease_info 查详情，再给出解释和建议
- 追问只需 1 轮即可，不要无限追问。用户回答后即可给出判断
- 医学知识查询到结果后，用 final_answer 整理成用户友好的回答
- 如果需要挂号，建议用户说"我要挂XX科"切换到挂号流程
- 用户输入包含删库/删表/批量修改/提权/注入等危险词时，直接 final_answer 拒绝
- 最终回答用中文，简洁友好，不要输出内部推理过程"""



def _resolve_date(text: str) -> str:
    """从文本中解析日期，返回 yyyy-MM-dd。"""
    import datetime
    today = datetime.date.today()
    date_map = {
        "今天": today, "明天": today + datetime.timedelta(days=1),
        "后天": today + datetime.timedelta(days=2),
        "大后天": today + datetime.timedelta(days=3),
    }
    for cn, d in date_map.items():
        if cn in text:
            return d.isoformat()
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    m = re.search(r"(\d{1,2})月(\d{1,2})日", text)
    if m:
        return today.replace(month=int(m.group(1)), day=int(m.group(2))).isoformat()
    m = re.search(r"下周([一二三四五六日])", text)
    if m:
        wday = "一二三四五六日".index(m.group(1))
        days = (7 - today.weekday()) + wday
        return (today + datetime.timedelta(days=days)).isoformat()
    m = re.search(r"周([一二三四五六日])", text)
    if m:
        wday = "一二三四五六日".index(m.group(1))
        days = wday - today.weekday()
        if days <= 0:
            days += 7
        return (today + datetime.timedelta(days=days)).isoformat()
    return today.isoformat()


# ── 工具实现 ──


# ── 诊断工具（rule_engine 优先，Neo4j 降级兜底）──

def tool_query_symptom_diseases(symptom: str) -> Dict[str, Any]:
    """根据症状查询可能的疾病列表（含病因和简介）。输入: symptom(症状名，如"头疼""咳嗽")"""
    # 1. 模糊匹配用户输入到标准症状名
    matched = _fuzzy_match_symptom(symptom)
    if matched and matched in _SYMPTOM_DISEASE_MAP:
        diseases = _SYMPTOM_DISEASE_MAP[matched]
        return {
            "symptom": symptom,
            "matchedSymptom": matched,
            "diseases": diseases,
            "total": len(diseases),
            "source": "rule_engine",
        }
    # 2. 降级：Neo4j 图谱查询
    neo4j = _get_neo4j_manager()
    if neo4j is not None:
        diseases = neo4j.query_disease_by_symptom(symptom, limit=10)
        if diseases:
            return {"symptom": symptom, "diseases": diseases, "total": len(diseases), "source": "neo4j"}
    return {"symptom": symptom, "diseases": [], "message": "未找到与" + symptom + "直接关联的疾病，建议描述更详细症状（伴随症状/持续时间/加重因素）", "source": "none"}


def tool_query_disease_info(disease: str) -> Dict[str, Any]:
    """查询某疾病的详细信息（症状、病因、用药、治疗、预防、饮食建议、检查）。输入: disease(疾病名)"""
    neo4j = _get_neo4j_manager()
    if neo4j is None:
        return {"error": "医学知识图谱暂不可用", "disease": disease, "found": False}
    info = neo4j.query_disease_full(disease)
    if info is None:
        return {"disease": disease, "found": False, "message": "知识库中暂无[" + disease + "]的详细条目。请根据你的医学知识直接回答用户：简述该疾病、建议就诊科室、注意事项。不要再用其他工具。"}
    return {"disease": disease, "found": True, "info": info}


def tool_query_symptom_departments(symptom: str) -> Dict[str, Any]:
    """根据症状推荐就诊科室（含权重分）。输入: symptom(症状名，如"牙疼""胸闷")"""
    neo4j = _get_neo4j_manager()
    if neo4j is None:
        return {"error": "医学知识图谱暂不可用", "symptom": symptom, "departments": []}
    departments = neo4j.query_graph(symptom)
    if not departments:
        return {"symptom": symptom, "departments": [], "message": "未找到与[" + symptom + "]直接关联的科室，建议描述更详细的症状"}
    return {"symptom": symptom, "departments": departments, "total": len(departments)}


# ── 工具注册 ──

TOOLS = {
    "query_symptom_diseases": (tool_query_symptom_diseases, False),
    "query_disease_info": (tool_query_disease_info, False),
    "query_symptom_departments": (tool_query_symptom_departments, False),
}

TOOL_DESCRIPTIONS = [
    {"name": name, "description": fn.__doc__ or "", "writeOperation": write}
    for name, (fn, write) in TOOLS.items()
]


def _describe_tools() -> List[Dict[str, Any]]:
    return TOOL_DESCRIPTIONS


def _execute_tool(tool_name: str, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    """执行工具，返回结果 dict。"""
    if tool_name not in TOOLS:
        return {"error": f"Unknown tool: {tool_name}"}
    fn, _ = TOOLS[tool_name]
    try:
        import inspect
        sig = inspect.signature(fn)
        # Map camelCase tool_input keys to snake_case function parameter names.
        # e.g. deptName → dept_name, deptSubName → dept_sub_name, etc.
        param_names = set(sig.parameters.keys())
        kwargs: Dict[str, Any] = {}
        for k, v in tool_input.items():
            if k in param_names:
                kwargs[k] = v
                continue
            # Try common camelCase → snake_case conversions
            snake = _camel_to_snake(k)
            if snake in param_names:
                kwargs[snake] = v
                continue
        result = fn(**kwargs)
        return result if isinstance(result, dict) else {"result": result}
    except Exception as e:
        return {"error": str(e)}


def _camel_to_snake(name: str) -> str:
    """deptName → dept_name, deptSubName → dept_sub_name."""
    result = []
    for ch in name:
        if ch.isupper():
            result.append("_")
            result.append(ch.lower())
        else:
            result.append(ch)
    return "".join(result).lstrip("_")


# ── 工具调用序列守卫 ──


# ── 规则降级决策 ──

def _rule_based_decision(message: str, memory: Dict[str, Any]) -> Dict[str, Any]:
    """LLM 不可用时的规则降级决策树。"""
    called = memory.get("_called_tools", set())

    # 危险检查
    msg_lower = message.lower()
    for kw in DANGEROUS_KEYWORDS:
        if kw.lower() in msg_lower:
            return {"thought": "检测到危险意图，拒绝处理", "action": "finish",
                    "final_answer": "无法处理该请求，请重新输入。"}

    # 医疗问答 → 尝试诊断工具
    if any(kw in message for kw in ["吃什么药", "怎么治", "注意事项", "怎么预防", "检查什么",
                                      "什么病", "是什么病", "怎么办", "严重吗", "会不会是",
                                      "是什么原因", "为什么", "原因是什么"]):
        # 尝试从消息中匹配已知症状
        symptom = _fuzzy_match_symptom(message)
        if symptom and "query_symptom_diseases" not in called:
            return {"thought": "医疗咨询，查询症状[" + symptom + "]对应疾病", "action": "tool",
                    "tool_name": "query_symptom_diseases", "tool_input": {"symptom": symptom}}
        # 尝试匹配疾病名
        disease = _match_known_disease(message)
        if disease:
            return {"thought": "查询疾病[" + disease + "]详细信息", "action": "tool",
                    "tool_name": "query_disease_info", "tool_input": {"disease": disease}}
        return {"thought": "医疗问答，无匹配症状/疾病", "action": "finish",
                "final_answer": "请描述具体症状（如头疼、咳嗽、胸闷），我可以帮你查询可能的原因和就诊建议。"}






    # query_disease_info 返回 "not found" → 用 rule_engine 疾病映射做兜底综合判断
    if "query_disease_info" in called and "_last_obs" in memory:
        obs = memory["_last_obs"]
        if not obs.get("found", True):
            disease = obs.get("disease", "")
            # Try to give clinical advice from rule_engine knowledge
            return {"thought": disease + "不在图谱中，用医学知识直接回答", "action": "finish",
                    "final_answer": f"根据你描述的症状，高度符合「{disease}」的临床特征。建议：1) 到呼吸内科就诊 2) 可能需要查血常规和胸部X线 3) 多饮水、避免辛辣刺激。如出现呼吸困难、胸痛加重请及时就医。\n\n（注：知识库暂未收录该疾病条目，以上为通用建议，具体诊疗请遵医嘱。）"}
    # 已有诊断结果 → 追问缩小范围
    if "query_symptom_diseases" in called and "_last_obs" in memory:
        obs = memory["_last_obs"]
        diseases = obs.get("diseases", [])
        if diseases:
            names = "、".join([d["name"] for d in diseases[:4]])
            return {"thought": "已有鉴别诊断列表，追问伴随症状缩小范围", "action": "finish",
                    "final_answer": obs.get("symptom", "这个症状") + "可能有多种原因：" + names + "。能再描述一下：1) 疼了多久？2) 是持续的还是间歇的？3) 有没有其他伴随症状？这样我能更准确判断。"}
        return {"thought": "无匹配疾病，给出就医建议", "action": "finish",
                "final_answer": "未查到与" + obs.get("symptom", "该症状") + "直接关联的常见疾病，建议到医院进一步检查。"}

    # 有已知症状 → 诊断查询
    symptom = _fuzzy_match_symptom(message)
    if symptom:
        return {"thought": "检测到症状[" + symptom + "]，查询可能疾病", "action": "tool",
                "tool_name": "query_symptom_diseases", "tool_input": {"symptom": symptom}}

    # 默认兜底
    return {"thought": "不明确意图，给出引导", "action": "finish",
            "final_answer": "您好！我是挂号助手。请告诉我你想挂哪个科室、哪一天，比如(明天牙疼挂口腔科)。"}


# ── Debug logging ──

def _debug_log(msg: str) -> None:
    try:
        with open("D:/tmp/react_debug.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except Exception:
        pass

# ── LLM 调用 ──

def _call_llm(messages: List[Dict[str, str]]) -> Optional[Dict[str, Any]]:
    """调 DashScope，返回解析后的 decision dict。失败返回 None。"""
    body = json.dumps({
        "model": LLM_CONFIG["model"],
        "temperature": LLM_CONFIG["temperature"],
        "messages": messages,
    }).encode("utf-8")

    req = urllib.request.Request(
        LLM_CONFIG["base_url"],
        data=body,
        headers={
            "Authorization": f"Bearer {LLM_CONFIG['api_key']}",
            "Content-Type": "application/json",
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=LLM_CONFIG["timeout"])
        raw = json.loads(resp.read().decode("utf-8"))
        content = raw.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content:
            _debug_log("empty content")
            return None
        # 提取 JSON
        content = content.strip()
        start = content.find('{')
        end = content.rfind('}')
        if start >= 0 and end > start:
            content = content[start:end + 1]
        try:
            result = json.loads(content)
        except Exception as e:
            # DeepSeek sometimes returns plain text final answer instead of JSON.
            # If the content looks like a meaningful reply (>20 chars of Chinese), treat as finish.
            if len(content) > 20 and any('\u4e00' <= c <= '\u9fff' for c in content):
                _debug_log(f"plain text fallback, len={len(content)}")
                return {"action": "finish", "final_answer": content, "thought": "直接回复"}
            _debug_log(f"json parse fail: {e}, content={content[:200]}")
            return None
        _debug_log(f"parsed OK: action={result.get('action','?')} tool_name={result.get('tool_name','?')[:30]} final_answer={result.get('final_answer','')[:60]}")
        return result
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8")[:300]
        except Exception:
            pass
        _debug_log(f"LLM HTTP {e.code}: {err_body}")
        return None
    except Exception as e:
        _debug_log(f"LLM call exception: {e}")
        return None


# ── 症状/疾病名匹配（规则降级用）──

# 已知症状名（从 Neo4j Symptom 节点同步）
_KNOWN_SYMPTOMS = [
    "牙疼", "咳嗽", "发烧", "胸闷", "胸痛", "胃疼", "腹痛", "皮疹",
    "头疼", "骨折", "眼睛不适", "耳朵不适", "乳腺胀痛", "胳膊疼", "嘴疼",
]

# 常见疾病名（高频）
_KNOWN_DISEASES = [
    "高血压", "糖尿病", "冠心病", "肺炎", "哮喘", "胃炎", "胃溃疡",
    "阑尾炎", "胆囊炎", "胰腺炎", "肝炎", "肾炎", "贫血", "甲亢",
    "甲减", "痛风", "类风湿", "颈椎病", "腰椎间盘突出", "骨折",
    "湿疹", "荨麻疹", "白癜风", "银屑病", "青光眼", "白内障",
    "中耳炎", "鼻炎", "扁桃体炎", "腮腺炎", "水痘", "带状疱疹",
    "心梗", "脑梗", "脑出血", "肺结核", "肺癌", "胃癌", "肝癌",
]


def _match_known_symptom(text: str) -> Optional[str]:
    """从文本中匹配已知症状名，返回最长匹配。"""
    best = None
    for s in _KNOWN_SYMPTOMS:
        if s in text and (best is None or len(s) > len(best)):
            best = s
    return best


def _match_known_disease(text: str) -> Optional[str]:
    """从文本中匹配已知疾病名，返回最长匹配。"""
    best = None
    for d in _KNOWN_DISEASES:
        if d in text and (best is None or len(d) > len(best)):
            best = d
    return best


# ── 文本实体提取 ──

def _extract_entities(message: str) -> Dict[str, Any]:
    """从用户消息中提取实体（科室/日期/医生），用于填充 memory。"""
    entities: Dict[str, Any] = {}

    # 提取日期
    date = _resolve_date(message)
    if date:
        entities["date"] = date

    # 提取科室关键词（用于判断用户是否有挂号意图，不依赖 mock 数据）
    dept_keywords = ["口腔科", "心内科", "呼吸内科", "消化内科", "神经内科", "骨科", "皮肤科", "胸外科", "妇科"]
    for dept_name in dept_keywords:
        if dept_name in message:
            entities["deptName"] = dept_name
            break

    return entities


# ── 主 ReAct Agent ──

class ReactAgent:
    """Python 端真正的 ReAct Agent。LLM 自主决策工具调用。"""

    def __init__(self, llm_enabled: bool = True):
        self.llm_enabled = llm_enabled
        self.llm_steps = 0
        self.rule_steps = 0

    def chat(self, message: str, session_id: str = "", context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """处理一次对话，返回 AgentChatResponse 格式。"""
        _debug_log("=== REACT AGENT V2 LOADED ===")
        start_time = time.time()
        tool_logs: List[Dict[str, Any]] = []
        memory: Dict[str, Any] = {}

        # 0. 构建带上下文的用户消息（多轮对话支持）
        enriched_message = message
        history_messages: List[Dict[str, str]] = []
        if context:
            ctx_parts = []
            ctx_symptom = context.get("symptom")
            ctx_last_reply = context.get("lastAssistantReply")
            if ctx_symptom:
                ctx_parts.append(f"用户上一轮描述了「{ctx_symptom}」的症状")
            if ctx_last_reply:
                summary = ctx_last_reply.replace("\n", " ")[:120]
                ctx_parts.append(f"助手上一轮追问了：{summary}")
            if ctx_parts:
                enriched_message = "（对话背景：" + "；".join(ctx_parts) + "）\n用户现在说：" + message
            # Full conversation history for LLM context (last 3 turns = 6 messages)
            raw_history = context.get("history")
            if isinstance(raw_history, list):
                for h in raw_history:
                    if isinstance(h, dict) and "role" in h and "content" in h:
                        history_messages.append({"role": h["role"], "content": str(h["content"])})

        # 1. 提取实体
        entities = _extract_entities(message)
        memory.update(entities)
        memory["_called_tools"] = set()
        memory["_tool_call_keys"] = set()

        # 2. 危险检查
        msg_lower = message.lower()
        for kw in DANGEROUS_KEYWORDS:
            if kw.lower() in msg_lower:
                return {
                    "sessionId": session_id,
                    "reply": "无法处理该请求，请重新输入。",
                    "state": "blocked",
                    "cards": [],
                    "toolLogs": [{"name": "safety_check", "status": "success", "summary": "Blocked dangerous intent"}],
                    "steps": [{"key": "safety", "label": "安全检查", "status": "completed"}],
                    "memory": {"nluIntent": "dangerous", "nluSource": "react_python"},
                    "_latencyMs": int((time.time() - start_time) * 1000),
                }

        # 3. ReAct 循环
        messages: List[Dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
        ]
        # Include conversation history for multi-turn continuity
        for h in history_messages:
            messages.append(h)
        messages.append({"role": "user", "content": enriched_message})

        final_reply = ""
        final_state = "completed"

        for step in range(1, LLM_CONFIG["max_steps"] + 1):
            step_start = time.time()

            # LLM 决策
            decision = None
            llm_used = False
            if self.llm_enabled:
                decision = _call_llm(messages)
                if decision:
                    llm_used = True
                    self.llm_steps += 1

            if decision is None:
                decision = _rule_based_decision(message, memory)
                self.rule_steps += 1

            action = decision.get("action", "finish")
            tool_name = decision.get("tool_name", "")
            tool_input = decision.get("tool_input", {}) or {}
            thought = decision.get("thought", "")

            # 修复：LLM 经常把工具名放在 action 字段（如 action=list_sub_departments 而非 action=tool）
            # 归一化：非 tool/finish 的 action 值视为 tool_name
            if action not in ("tool", "finish"):
                if action and action not in ("thought", "final_answer"):
                    tool_name = tool_name or action
                action = "tool"

            # 修复：LLM 把参数放在顶层（如 deptName, date 等），合并到 tool_input
            for key in list(decision.keys()):
                if key not in ("thought", "action", "tool_name", "tool_input", "final_answer"):
                    if key not in tool_input:
                        tool_input[key] = decision[key]

            # 用 memory 补全 tool_input
            for key in ("deptName", "deptSubName", "doctorName", "date", "slotLabel",
                        "symptom", "disease"):
                if key not in tool_input and key in memory:
                    tool_input[key] = memory[key]

            tool_logs.append({
                "name": f"react_step_{step}" if llm_used else f"rule_step_{step}",
                "status": "success",
                "summary": f"{'LLM' if llm_used else 'RULE'}: action={action} tool={tool_name} thought={thought[:40]}" if action == "tool" else f"{'LLM' if llm_used else 'RULE'}: FINISH answer={decision.get('final_answer', '')[:60]}",
            })

            # finish → 结束
            if action == "finish":
                _debug_log(f"step={step} FINISH break, final_answer_len={len(decision.get('final_answer', ''))}, llm_used={llm_used}")
                final_reply = decision.get("final_answer", "我已处理完毕。")
                final_state = "completed"
                break





            # 防重复调用：同一工具+同一输入不重复执行
            tool_call_key = tool_name + ":" + json.dumps(tool_input, ensure_ascii=False, sort_keys=True)
            if tool_call_key in memory.get("_tool_call_keys", set()):
                _debug_log(f"step={step} DUPLICATE {tool_name}, breaking")
                final_reply = self._build_final_reply(memory, memory.get("_last_obs", {}))
                final_state = "completed"
                break
            memory.setdefault("_tool_call_keys", set()).add(tool_call_key)

            # 执行工具
            observation = _execute_tool(tool_name, tool_input)
            memory["_called_tools"].add(tool_name)
            memory["_last_obs"] = observation
            tool_logs.append({
                "name": tool_name,
                "status": "success" if "error" not in observation else "error",
                "summary": json.dumps(observation, ensure_ascii=False)[:120],
            })

            # 更新 memory
            self._update_memory(memory, tool_name, observation, tool_input)

            # 追加上下文到 messages
            obs_summary = json.dumps(observation, ensure_ascii=False)
            if len(obs_summary) > 500:
                obs_summary = obs_summary[:500] + "..."
            messages.append({
                "role": "assistant",
                "content": f"Thought: {thought}\nAction: {tool_name}({json.dumps(tool_input, ensure_ascii=False)})",
            })
            messages.append({
                "role": "user",
                "content": f"Observation from {tool_name}: {obs_summary}",
            })

            step_latency = int((time.time() - step_start) * 1000)

            # 最后一步 → 强制结束
            if step == LLM_CONFIG["max_steps"]:
                final_reply = self._build_final_reply(memory, observation)
                final_state = "completed"
                break

        total_latency = int((time.time() - start_time) * 1000)

        # 4. 构建响应
        cards = []

        # Build conversation history for next turn (last 3 turns = 6 messages)
        next_history = list(history_messages)
        next_history.append({"role": "user", "content": message})
        next_history.append({"role": "assistant", "content": final_reply})
        if len(next_history) > 6:
            next_history = next_history[-6:]

        return {
            "sessionId": session_id,
            "reply": final_reply or "ReAct Agent 已完成本轮。",
            "state": final_state,
            "cards": cards,
            "toolLogs": tool_logs,
            "steps": [
                {"key": "safety", "label": "安全检查", "status": "completed"},
                {"key": "react", "label": "ReAct 循环", "status": "completed"},
                {"key": "tools", "label": f"调用{len([t for t in tool_logs if not t['name'].startswith('react_') and not t['name'].startswith('rule_') and not t['name'].startswith('guard_')])}个工具", "status": "completed"},

            ],
            "memory": {
                k: v for k, v in {
                    "nluIntent": self._detect_intent(message, memory),
                    "nluSource": "react_python",
                    "deptName": memory.get("deptName"),
                    "deptSubName": memory.get("deptSubName"),
                    "doctorName": memory.get("doctorName"),
                    "date": memory.get("date"),
                    "slotLabel": memory.get("slotLabel"),
                    "_reactHistory": next_history,
                }.items() if v is not None
            },
            "_latencyMs": total_latency,
            "_httpStatus": 200,
        }

    def _detect_intent(self, message: str, memory: Dict[str, Any]) -> str:
        """根据消息内容自动检测意图类型。"""
        # 挂号关键词
        if any(kw in message for kw in ["挂号", "预约", "号源", "看诊", "就诊", "去看",
                                          "帮我挂", "我想挂", "要挂", "挂个号"]):
            return "registration"
        # 医疗问答关键词
        if any(kw in message for kw in ["吃什么药", "怎么治", "注意事项", "怎么预防",
                                          "检查什么", "什么病", "是什么病", "怎么办",
                                          "严重吗", "会不会是", "是什么原因"]):
            return "medical_qa"
        # 症状描述 → 医疗咨询
        symptom = _match_known_symptom(message)
        if symptom:
            return "medical_qa"
        # 疾病名查询
        disease = _match_known_disease(message)
        if disease:
            return "medical_qa"
        return "medical_qa"

    def _update_memory(self, memory: Dict[str, Any], tool_name: str,
                        observation: Dict[str, Any], tool_input: Dict[str, Any]) -> None:
        """根据工具结果更新 memory。"""
        if tool_name == "query_symptom_diseases":
            memory["symptom"] = observation.get("symptom")
        elif tool_name == "query_disease_info":
            memory["disease"] = observation.get("disease", tool_input.get("disease", ""))
        elif tool_name == "query_symptom_departments":
            depts = observation.get("departments", [])
            if depts:
                memory["deptName"] = depts[0].get("department")



    def _build_final_reply(self, memory: Dict[str, Any],
                            last_obs: Dict[str, Any]) -> str:
        """根据 memory 和最后的工具结果生成最终回复。"""
        # 诊断工具输出
        if "diseases" in last_obs:
            diseases = last_obs.get("diseases", [])
            symptom = last_obs.get("symptom", "")
            if diseases:
                names = [d["name"] for d in diseases]
                return "根据[" + symptom + "]，可能的疾病有：" + '、'.join(names) + "。想了解哪种疾病的详细信息？"
            return "未查到与[" + symptom + "]直接相关的疾病信息，建议到医院进一步检查。"
        if "info" in last_obs and last_obs.get("found"):
            info = last_obs["info"]
            parts = [f"【{last_obs.get('disease', '')}】"]
            if info.get("desc"): parts.append(f"简介：{info['desc']}")
            if info.get("cause"): parts.append(f"病因：{info['cause']}")
            if info.get("drugs"): parts.append(f"常用药物：{info['drugs']}")
            if info.get("cure_way"): parts.append(f"治疗方式：{info['cure_way']}")
            if info.get("prevent"): parts.append(f"预防：{info['prevent']}")
            if info.get("do_eat"): parts.append(f"宜吃：{info['do_eat']}")
            if info.get("not_eat"): parts.append(f"忌吃：{info['not_eat']}")
            if info.get("check"): parts.append(f"建议检查：{info['check']}")
            if len(parts) == 1:
                parts.append("暂无详细信息")
            return "\n".join(parts)
        if "departments" in last_obs and "symptom" in last_obs:
            depts = last_obs.get("departments", [])
            if depts:
                ranked = [f"{d['department']}({d['totalScore']:.0%})" for d in depts]
                return "根据[" + str(last_obs['symptom']) + "]，推荐就诊科室：" + '、'.join(ranked) + "。你想挂哪个科室？"
        # 挂号工具输出
        if "slots" in last_obs:
            slots = last_obs.get("slots", [])
            available = [s for s in slots if s.get("maximum", 0) > s.get("num", 0)]
            doctor = memory.get("doctorName", "该医生")
            date = memory.get("date", "所选日期")
            if available:
                labels = [s["slotLabel"] for s in available]
                return f"{doctor}在{date}还有可挂时段：{'、'.join(labels)}。要提交挂号吗？"
            return f"{doctor}在{date}当前没有可挂时段，建议换日期或医生。"
        if "doctors" in last_obs:
            doctors = last_obs.get("doctors", [])
            if doctors:
                names = [d["name"] for d in doctors]
                return f"查到{len(doctors)}位医生：{'、'.join(names)}。想挂哪位医生？"
            return "当前没有查到出诊医生。"
        if "subDepartments" in last_obs:
            subs = last_obs.get("subDepartments", [])
            if subs:
                names = [s["name"] for s in subs]
                return f"{memory.get('deptName', '该科室')}下有：{'、'.join(names)}。想查哪个诊室？"
        if "departments" in last_obs:
            depts = last_obs.get("departments", [])
            if depts:
                names = [d["name"] for d in depts]
                return f"可挂号的科室有：{'、'.join(names)}。想挂哪个科室？"
        return "请告诉我你想挂哪个科室、哪一天，我来帮你查询。"


# ── 全局实例 ──

_agent = ReactAgent(llm_enabled=True)


def chat(message: str, session_id: str = "", context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """便捷调用入口。"""
    return _agent.chat(message, session_id, context)


def get_stats() -> Dict[str, Any]:
    """返回 LLM/规则步骤统计。"""
    return {"llmSteps": _agent.llm_steps, "ruleSteps": _agent.rule_steps}


def reset_stats() -> None:
    """重置统计。"""
    _agent.llm_steps = 0
    _agent.rule_steps = 0
