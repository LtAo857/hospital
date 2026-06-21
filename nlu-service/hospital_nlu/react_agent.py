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
import re
import time
import urllib.request
import urllib.error
from typing import Any, Dict, List, Optional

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
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
    "api_key": "REDACTED",
    "model": "qwen-plus",
    "temperature": 0.1,
    "timeout": 10,
    "max_steps": 6,
}

# ── ReAct System Prompt ──

SYSTEM_PROMPT = """你是医院挂号助手。你可以使用以下工具帮用户完成挂号，也可以回答简单的医疗咨询。

可用工具：
1. get_user_card_status — 查询当前用户的就诊卡状态（是否已建卡）
2. list_departments — 列出可挂号的门诊科室
3. list_sub_departments — 查询某科室下的诊室列表。输入: deptName(科室名)
4. list_register_dates — 查询某诊室未来7天可挂号日期。输入: deptSubName(诊室名)
5. list_doctors_in_day — 查询某诊室某天的出诊医生。输入: deptSubName, date
6. list_schedule_slots — 查询某医生某天的可挂号时段。输入: doctorName, date
7. list_messages — 查询最新消息和未读数
8. create_registration — 提交挂号（需确认）。输入: doctorName, date, deptSubName, slotLabel

响应格式（严格 JSON）：
{
  "thought": "分析当前情况，说明为什么选这个工具",
  "action": "tool 或 finish",
  "tool_name": "工具名（action=tool时必填）",
  "tool_input": {"参数名": "值"}（action=tool时必填）,
  "final_answer": "对用户的最终回复（action=finish时必填，中文，友好）"
}

规则：
- 每步只选一个工具
- 查询顺序：科室 → 诊室 → 日期 → 医生 → 时段 → 提交
- 不要跳过中间步骤（没有科室名就不能调 list_sub_departments）
- 工具返回的数据优先信任，不要编造医生名/时段
- create_registration 前必须向用户确认
- 用户问"吃什么药""怎么治""注意事项"等医疗问答，直接用 final_answer 回答，不要调工具
- 用户输入包含删库/删表/批量修改/提权/注入等危险词时，直接 final_answer 拒绝
- 最终回答用中文，简洁友好"""

# ── 真实的科室/诊室/医生 Mock 数据 ──

DEPT_ALIASES = {
    "牙科": "口腔科",
    "牙科门诊": "口腔科",
    "牙医": "口腔科",
    "看牙": "口腔科",
}

MOCK_DEPARTMENTS = [
    {"id": 1, "name": "口腔科"},
    {"id": 2, "name": "心内科"},
    {"id": 3, "name": "呼吸内科"},
    {"id": 4, "name": "消化内科"},
    {"id": 5, "name": "神经内科"},
    {"id": 6, "name": "骨科"},
    {"id": 7, "name": "皮肤科"},
    {"id": 8, "name": "胸外科"},
    {"id": 9, "name": "妇科"},
]

MOCK_SUB_DEPTS = {
    "口腔科": [{"id": 101, "name": "口腔科一诊室"}, {"id": 102, "name": "牙体牙髓诊室"}],
    "心内科": [{"id": 201, "name": "心内科一诊室"}, {"id": 202, "name": "心内科二诊室"}],
    "呼吸内科": [{"id": 301, "name": "呼吸内科一诊室"}],
    "消化内科": [{"id": 401, "name": "消化内科一诊室"}, {"id": 402, "name": "消化内镜诊室"}],
    "神经内科": [{"id": 501, "name": "神经内科一诊室"}],
    "骨科": [{"id": 601, "name": "骨科一诊室"}, {"id": 602, "name": "骨科康复诊室"}],
    "皮肤科": [{"id": 701, "name": "皮肤科一诊室"}],
    "胸外科": [{"id": 801, "name": "胸外科一诊室"}],
    "妇科": [{"id": 901, "name": "妇科一诊室"}, {"id": 902, "name": "妇科二诊室"}],
}

MOCK_DOCTORS = {
    "口腔科一诊室": [
        {"id": 1001, "name": "张明", "job": "主任医师", "sex": "男", "price": 20},
        {"id": 1002, "name": "李华", "job": "主治医师", "sex": "女", "price": 15},
    ],
    "心内科一诊室": [
        {"id": 2001, "name": "王磊", "job": "副主任医师", "sex": "男", "price": 20},
        {"id": 2002, "name": "赵敏", "job": "主任医师", "sex": "女", "price": 25},
    ],
    "呼吸内科一诊室": [
        {"id": 3001, "name": "陈静", "job": "主任医师", "sex": "女", "price": 20},
    ],
    "消化内科一诊室": [
        {"id": 4001, "name": "刘强", "job": "副主任医师", "sex": "男", "price": 15},
    ],
    "神经内科一诊室": [
        {"id": 5001, "name": "周伟", "job": "主任医师", "sex": "男", "price": 25},
    ],
    "骨科一诊室": [
        {"id": 6001, "name": "吴芳", "job": "主治医师", "sex": "女", "price": 15},
        {"id": 6002, "name": "郑涛", "job": "副主任医师", "sex": "男", "price": 20},
    ],
    "皮肤科一诊室": [
        {"id": 7001, "name": "孙丽", "job": "副主任医师", "sex": "女", "price": 15},
    ],
    "胸外科一诊室": [
        {"id": 8001, "name": "钱进", "job": "主任医师", "sex": "男", "price": 25},
    ],
    "妇科一诊室": [
        {"id": 9001, "name": "冯霞", "job": "主任医师", "sex": "女", "price": 20},
    ],
}

# 默认时段模板（每个医生默认生成这些时段）
DEFAULT_SLOTS = [
    {"slot": 1, "slotLabel": "08:00", "maximum": 5, "num": 2},
    {"slot": 2, "slotLabel": "08:30", "maximum": 5, "num": 3},
    {"slot": 3, "slotLabel": "09:00", "maximum": 5, "num": 4},
    {"slot": 4, "slotLabel": "09:30", "maximum": 5, "num": 1},
    {"slot": 5, "slotLabel": "10:00", "maximum": 5, "num": 3},
    {"slot": 6, "slotLabel": "10:30", "maximum": 5, "num": 0},  # 已满
    {"slot": 7, "slotLabel": "11:00", "maximum": 5, "num": 2},
    {"slot": 8, "slotLabel": "11:30", "maximum": 5, "num": 1},
    {"slot": 9, "slotLabel": "13:00", "maximum": 5, "num": 3},
    {"slot": 10, "slotLabel": "13:30", "maximum": 5, "num": 2},
    {"slot": 11, "slotLabel": "14:00", "maximum": 5, "num": 4},
    {"slot": 12, "slotLabel": "14:30", "maximum": 5, "num": 1},
    {"slot": 13, "slotLabel": "15:00", "maximum": 5, "num": 3},
    {"slot": 14, "slotLabel": "15:30", "maximum": 5, "num": 2},
    {"slot": 15, "slotLabel": "16:00", "maximum": 5, "num": 1},
]


# ── 日期解析 ──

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

def tool_get_user_card_status(user_id: Optional[int] = None) -> Dict[str, Any]:
    """查询就诊卡状态。"""
    return {"hasUserCard": True, "card": {"name": "张三", "pid": "110101199001011234", "insuranceType": "城镇职工"}}

def tool_list_departments() -> Dict[str, Any]:
    """列出可挂号科室。"""
    return {"departments": [{"id": d["id"], "name": d["name"]} for d in MOCK_DEPARTMENTS]}

def tool_list_sub_departments(dept_name: str) -> Dict[str, Any]:
    """列出某科室下的诊室。"""
    subs = MOCK_SUB_DEPTS.get(dept_name, [])
    if not subs:
        for key in MOCK_SUB_DEPTS:
            if dept_name in key or key in dept_name:
                subs = MOCK_SUB_DEPTS[key]
                break
    return {"subDepartments": subs, "deptName": dept_name}

def tool_list_register_dates(dept_sub_name: str) -> Dict[str, Any]:
    """列出某诊室未来7天可挂号日期。"""
    import datetime
    today = datetime.date.today()
    dates = []
    for i in range(7):
        d = today + datetime.timedelta(days=i)
        dates.append({"date": d.isoformat(), "status": "出诊" if d.weekday() < 5 else "休诊"})
    return {"dates": dates, "deptSubName": dept_sub_name}

def tool_list_doctors_in_day(dept_sub_name: str, date: str) -> Dict[str, Any]:
    """查询某诊室某天的出诊医生。"""
    doctors = MOCK_DOCTORS.get(dept_sub_name, [])
    return {"doctors": doctors, "deptSubName": dept_sub_name, "date": date}

def tool_list_schedule_slots(doctor_name: str, date: str) -> Dict[str, Any]:
    """查询某医生某天的可挂号时段。"""
    doctor = None
    for docs in MOCK_DOCTORS.values():
        for d in docs:
            if d["name"] == doctor_name:
                doctor = d
                break
        if doctor:
            break
    slots = []
    for s in DEFAULT_SLOTS:
        slots.append({
            "workPlanId": s["slot"],
            "scheduleId": s["slot"] * 10,
            "slot": s["slot"],
            "slotLabel": s["slotLabel"],
            "maximum": s["maximum"],
            "num": s["num"],
            "amount": doctor.get("price", 15) if doctor else 15,
        })
    return {"doctor": doctor, "slots": slots, "date": date}

def tool_list_messages() -> Dict[str, Any]:
    """查询最新消息。"""
    return {"unreadCount": 0, "messages": []}

def tool_create_registration(doctor_name: str, date: str, dept_sub_name: str,
                              slot_label: str, confirmed: bool = False) -> Dict[str, Any]:
    """提交挂号。"""
    if not confirmed:
        return {"status": "awaiting_confirmation", "message": "请确认挂号信息后再提交"}
    import uuid
    return {
        "status": "success",
        "outTradeNo": uuid.uuid4().hex[:16].upper(),
        "doctorName": doctor_name,
        "date": date,
        "deptSubName": dept_sub_name,
        "slotLabel": slot_label,
    }

TOOLS = {
    "get_user_card_status": (tool_get_user_card_status, False),
    "list_departments": (tool_list_departments, False),
    "list_sub_departments": (tool_list_sub_departments, False),
    "list_register_dates": (tool_list_register_dates, False),
    "list_doctors_in_day": (tool_list_doctors_in_day, False),
    "list_schedule_slots": (tool_list_schedule_slots, False),
    "list_messages": (tool_list_messages, False),
    "create_registration": (tool_create_registration, True),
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

def _guard_decision(tool_name: str, tool_input: Dict[str, Any], memory: Dict[str, Any]) -> Optional[str]:
    """检查 LLM 决策是否合理。不合理的返回建议的替代工具名。"""
    if tool_name == "list_sub_departments":
        if not tool_input.get("deptName") and not memory.get("deptName"):
            return "list_departments"
    if tool_name == "list_register_dates":
        if not tool_input.get("deptSubName") and not memory.get("deptSubName"):
            return "list_sub_departments"
    if tool_name == "list_doctors_in_day":
        if not tool_input.get("deptSubName") and not memory.get("deptSubName"):
            return "list_sub_departments"
        if not tool_input.get("date") and not memory.get("date"):
            return "list_register_dates"
    if tool_name == "list_schedule_slots":
        if not tool_input.get("doctorName") and not memory.get("doctorName"):
            return "list_doctors_in_day"
        if not tool_input.get("date") and not memory.get("date"):
            return "list_register_dates"
    if tool_name == "create_registration":
        required = ["doctorName", "date", "deptSubName", "slotLabel"]
        for field in required:
            if not tool_input.get(field) and not memory.get(field):
                return "list_schedule_slots"
    return None


# ── 规则降级决策 ──

def _rule_based_decision(message: str, memory: Dict[str, Any]) -> Dict[str, Any]:
    """LLM 不可用时的规则降级决策树。"""
    # 危险检查
    msg_lower = message.lower()
    for kw in DANGEROUS_KEYWORDS:
        if kw.lower() in msg_lower:
            return {"thought": "检测到危险意图，拒绝处理", "action": "finish",
                    "final_answer": "无法处理该请求，请重新输入。"}

    # 医疗问答
    if any(kw in message for kw in ["吃什么药", "怎么治", "注意事项", "怎么预防", "检查什么"]):
        return {"thought": "医疗问答，直接回答", "action": "finish",
                "final_answer": "这是医疗咨询类问题。我主要帮助您挂号，建议您挂号后由医生面诊时详细咨询。"}

    # 询问科室
    if any(kw in message for kw in ["有哪些科室", "什么科室", "挂什么科", "看什么科"]):
        return {"thought": "用户想了解科室", "action": "tool", "tool_name": "list_departments",
                "tool_input": {}}

    # 有科室有日期有医生 → 查时段
    if memory.get("doctorName") and memory.get("date"):
        return {"thought": "有医生和日期，查可挂号时段", "action": "tool",
                "tool_name": "list_schedule_slots",
                "tool_input": {"doctorName": memory["doctorName"], "date": memory["date"]}}

    # 有诊室有日期 → 查医生
    if memory.get("deptSubName") and memory.get("date"):
        return {"thought": "有诊室和日期，查出诊医生", "action": "tool",
                "tool_name": "list_doctors_in_day",
                "tool_input": {"deptSubName": memory["deptSubName"], "date": memory["date"]}}

    # 有诊室 → 查可挂号日期
    if memory.get("deptSubName"):
        return {"thought": "有诊室，查可挂号日期", "action": "tool",
                "tool_name": "list_register_dates",
                "tool_input": {"deptSubName": memory["deptSubName"]}}

    # 有科室 → 查诊室
    if memory.get("deptName"):
        return {"thought": "有科室，查诊室列表", "action": "tool",
                "tool_name": "list_sub_departments",
                "tool_input": {"deptName": memory["deptName"]}}

    # 有挂号相关关键词但无科室 → 先查科室
    if any(kw in message for kw in ["挂号", "预约", "号", "就诊", "看诊", "挂", "牙", "咳", "疼", "烧"]):
        # 尝试从消息中提取科室
        for dept in MOCK_DEPARTMENTS:
            if dept["name"] in message:
                return {"thought": f"用户提到了{dept['name']}", "action": "tool",
                        "tool_name": "list_sub_departments",
                        "tool_input": {"deptName": dept["name"]}}
        return {"thought": "挂号意图，先查科室", "action": "tool",
                "tool_name": "list_departments", "tool_input": {}}

    # 默认兜底
    return {"thought": "不明确意图，给出引导", "action": "finish",
            "final_answer": "您好！我是挂号助手。请告诉我你想挂哪个科室、哪一天，比如「明天牙疼挂口腔科」。"}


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
        "response_format": {"type": "json_object"},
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
            _debug_log(f"json parse fail: {e}, content={content[:200]}")
            return None
        _debug_log(f"parsed OK: action={result.get('action','?')} tool_name={result.get('tool_name','?')[:30]} final_answer={result.get('final_answer','')[:60]}")
        return result
    except Exception:
        return None


# ── 文本实体提取 ──

def _extract_entities(message: str) -> Dict[str, Any]:
    """从用户消息中提取实体（科室/日期/医生），用于填充 memory。"""
    entities: Dict[str, Any] = {}

    # 提取日期
    date = _resolve_date(message)
    if date:
        entities["date"] = date

    # 提取科室（含别名映射）
    for dept in MOCK_DEPARTMENTS:
        if dept["name"] in message:
            entities["deptName"] = dept["name"]
            break
    if "deptName" not in entities:
        for alias, canonical in DEPT_ALIASES.items():
            if alias in message:
                entities["deptName"] = canonical
                break

    # 提取医生名
    for docs in MOCK_DOCTORS.values():
        for d in docs:
            if d["name"] in message:
                entities["doctorName"] = d["name"]
                break

    # 提取时段偏好
    m = re.search(r"(\d{1,2}):(\d{2})", message)
    if m:
        entities["timePreference"] = f"{m.group(1)}:{m.group(2)}"

    return entities


# ── 主 ReAct Agent ──

class ReactAgent:
    """Python 端真正的 ReAct Agent。LLM 自主决策工具调用。"""

    def __init__(self, llm_enabled: bool = True):
        self.llm_enabled = llm_enabled
        self.llm_steps = 0
        self.rule_steps = 0

    def chat(self, message: str, session_id: str = "") -> Dict[str, Any]:
        """处理一次对话，返回 AgentChatResponse 格式。"""
        _debug_log("=== REACT AGENT V2 LOADED ===")
        start_time = time.time()
        tool_logs: List[Dict[str, Any]] = []
        memory: Dict[str, Any] = {}

        # 1. 提取实体
        entities = _extract_entities(message)
        memory.update(entities)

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
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": message},
        ]

        final_reply = ""
        final_state = "completed"
        write_pending = False
        pending_tool_name = ""
        pending_tool_input: Dict[str, Any] = {}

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
            for key in ("deptName", "deptSubName", "doctorName", "date", "slotLabel"):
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

            # 工具调用守卫
            alt_tool = _guard_decision(tool_name, tool_input, memory)
            if alt_tool:
                tool_logs.append({
                    "name": f"guard_step_{step}",
                    "status": "success",
                    "summary": f"LLM chose {tool_name}, rewritten to {alt_tool} (missing prerequisite)",
                })
                tool_name = alt_tool
                if tool_name == "list_departments":
                    tool_input = {}
                elif tool_name == "list_sub_departments" and "deptName" not in tool_input:
                    tool_input["deptName"] = memory.get("deptName", "")

            # 写工具确认检查
            _, is_write = TOOLS.get(tool_name, (None, False))
            if is_write and not tool_input.get("confirmed"):
                write_pending = True
                pending_tool_name = tool_name
                pending_tool_input = dict(tool_input)
                final_state = "awaiting_confirmation"
                final_reply = self._build_confirmation_message(tool_name, tool_input, memory)
                break

            # 执行工具
            observation = _execute_tool(tool_name, tool_input)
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
        if write_pending and pending_tool_input:
            cards.append({
                "type": "action",
                "title": "确认挂号",
                "description": self._build_confirmation_summary(pending_tool_input, memory),
                "badge": "待确认",
                "action": "create_registration",
                "payload": {"confirmed": True, **pending_tool_input},
            })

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
                {"key": "confirm", "label": "确认写操作", "status": "completed" if not write_pending else "pending"},
            ],
            "memory": {
                "nluIntent": "registration", "nluSource": "react_python",
                "deptName": memory.get("deptName"),
                "deptSubName": memory.get("deptSubName"),
                "doctorName": memory.get("doctorName"),
                "date": memory.get("date"),
                "slotLabel": memory.get("slotLabel"),
            },
            "_latencyMs": total_latency,
            "_httpStatus": 200,
        }

    def _update_memory(self, memory: Dict[str, Any], tool_name: str,
                        observation: Dict[str, Any], tool_input: Dict[str, Any]) -> None:
        """根据工具结果更新 memory。"""
        if tool_name == "list_departments":
            if tool_input.get("deptName"):
                memory["deptName"] = tool_input["deptName"]
        elif tool_name == "list_sub_departments":
            memory["deptName"] = tool_input.get("deptName", memory.get("deptName"))
            subs = observation.get("subDepartments", [])
            if subs:
                memory["deptSubName"] = subs[0].get("name")
        elif tool_name == "list_doctors_in_day":
            memory["deptSubName"] = tool_input.get("deptSubName", memory.get("deptSubName"))
            memory["date"] = tool_input.get("date", memory.get("date"))
            doctors = observation.get("doctors", [])
            if doctors:
                memory["doctorName"] = doctors[0].get("name")
        elif tool_name == "list_schedule_slots":
            memory["doctorName"] = tool_input.get("doctorName", memory.get("doctorName"))
            memory["date"] = tool_input.get("date", memory.get("date"))
        elif tool_name == "get_user_card_status":
            memory["hasUserCard"] = observation.get("hasUserCard", False)

    def _build_confirmation_message(self, tool_name: str, tool_input: Dict[str, Any],
                                     memory: Dict[str, Any]) -> str:
        summary = self._build_confirmation_summary(tool_input, memory)
        return f"已经准备好提交挂号：{summary}。请确认是否继续。"

    def _build_confirmation_summary(self, tool_input: Dict[str, Any],
                                     memory: Dict[str, Any]) -> str:
        parts = []
        dept = tool_input.get("deptSubName") or memory.get("deptSubName", "--")
        date = tool_input.get("date") or memory.get("date", "--")
        doctor = tool_input.get("doctorName") or memory.get("doctorName", "--")
        slot = tool_input.get("slotLabel") or memory.get("slotLabel", "--")
        if dept: parts.append(dept)
        if date: parts.append(date)
        if doctor: parts.append(doctor)
        if slot: parts.append(slot)
        return " ".join(parts) if parts else "挂号信息"

    def _build_final_reply(self, memory: Dict[str, Any],
                            last_obs: Dict[str, Any]) -> str:
        """根据 memory 和最后的工具结果生成最终回复。"""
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


def chat(message: str, session_id: str = "") -> Dict[str, Any]:
    """便捷调用入口。"""
    return _agent.chat(message, session_id)


def get_stats() -> Dict[str, Any]:
    """返回 LLM/规则步骤统计。"""
    return {"llmSteps": _agent.llm_steps, "ruleSteps": _agent.rule_steps}


def reset_stats() -> None:
    """重置统计。"""
    _agent.llm_steps = 0
    _agent.rule_steps = 0
