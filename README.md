# 智慧医疗 AI 助手 — NLU 意图路由 + Worker 流水线 + ReAct 自主推理 + 多模态识别

患者端微信小程序 + Java 后端 + Python NLU 的智能医疗系统。Java Coordinator 统一路由入口，按场景分流至 4 条链路。

qq交流群：1081725203

## 页面预览

### AI 挂号助手

患者说“我想挂口腔科的号”，助手追问就诊日期。患者补充“明天上午”后，助手列出可选时段，选定号源后等待患者确认。

| ① 补充就诊日期 | ② 选择可预约时段 | ③ 核对挂号信息 |
|:---:|:---:|:---:|
| ![助手询问就诊日期，提供今天和明天两个选项](docs/images/preview/01-chat.png) | ![号源查询完成，展示口腔科两个可预约时段](docs/images/preview/02-slots.png) | ![挂号条件校验完成，等待患者确认提交](docs/images/preview/03-confirm.png) |

以上三张图使用 `ae799e3` 版本的 Vue 组件和模拟接口数据在浏览器中渲染，展示流程截至提交前的确认环节。

### 患者端与医院管理后台

<table>
  <tr>
    <th width="40%">患者端 · 首页</th>
    <th width="60%">管理后台 · 登录与首页</th>
  </tr>
  <tr>
    <td align="center">
      <img src="docs/images/preview/patient-home.png" alt="患者端首页的预约挂号入口、科室分类和名医专家列表" width="100%">
    </td>
    <td align="center">
      <img src="docs/images/preview/04-login.png" alt="智慧医疗挂号系统管理后台登录页" width="100%">
      <br>
      <img src="docs/images/preview/admin-home.png" alt="智慧医疗系统后台首页与左侧管理菜单" width="100%">
    </td>
  </tr>
</table>

## 项目结构

```
hospital
├── hospital-api-mysql          # 管理系统后端（Spring Boot）
├── hospital-vue                # 管理系统前端（Vue3 + ElementPlus）
├── patient-wx-api-mysql        # 小程序后端（Spring Boot）
├── patient-wx                  # 患者端小程序（UniApp）
├── nlu-service                 # NLU 推理服务（Python）
├── static-assets               # 静态图片与语音资源
├── sql                         # 数据库 SQL 与表结构文档
├── docs                        # 部署与设计文档
├── docker-compose.yml          # MySQL / Redis / Neo4j 一键编排
└── .env.example                # 环境变量配置模板
```

---

## 4 条链路总览

```
用户请求
  │
  ▼
┌──────────────────────────────────────────┐
│        Java Coordinator (8095)            │
│        统一入口 · NLU 解析 · 意图路由       │
└──────────────────┬───────────────────────┘
                   │
     ┌─────────────┼─────────────┐
     │             │             │
     ▼             ▼             ▼
  路径①②③       路径②         路径④
  NLU+Worker    ReAct         报告识别
  (8001→Java)   (8002)        (8002)
```

| 路径 | 典型输入 | NLU 意图 | 决策模式 | 说明 |
|---|---|---|---|---|
| ① 纯挂号 | "明天挂口腔科" | `registration` | **LLM Chain**（5 步固定流水线） | Worker 顺序执行：科室匹配→子科室→日期→医生→号源，Policy 校验后确认提交 |
| ② 纯咨询 | "头疼是什么原因" | `medical_qa` | **ReAct Agent**（LLM 自主决策，多轮推理） | Python ReAct + Neo4j 图谱，支持追问和鉴别诊断 |
| ③ 挂号+咨询 | "胸疼吃什么药挂什么科" | `registration` + `hasConsultDemand` | **NLU 分流**（挂号走 Worker，咨询走 Neo4j 问答） | NLU 识别意图后分流：Worker 负责挂号流程，Neo4j 静态管线回答用药/治疗问题 |
| ④ 检验报告单 | 上传化验单图片 | — | **单向流水线**（VL 提取 → 规则 → LLM 推理） | qwen-vl-plus 提取指标，COMBO_RULES 模式匹配，LLM 临床推理 |

---

## NLU 意图解析（Python :8001）

核心职责：一句话识别意图 + 提取槽位 + 查 Neo4j 图谱补充科室信息。

```
用户输入 "胸疼，女生，明天挂号"
  │
  ├─ ① 查 Neo4j 图谱：症状→科室（心内科/胸外科）
  ├─ ② 调 LLM (qwen-plus)：出 intent + slots + confidence
  └─ ③ LLM 超时/低置信度 → 降级 rules.py 规则引擎
```

**关键设计**：
- Python 管理解（intent + slots），Java 管执行（查 MySQL + 挂号提交）
- LLM confidence ≥ 0.75 直接用，否则自动降级规则引擎（10 个纯函数）
- 科室三级兜底：Neo4j 图谱 → 静态映射表 → 原文匹配
- 症状模糊匹配：jieba 分词 + 同义词词典（13 个标准症状、80+ 口语变体）
- 高危意图（删库/注入/批量修改）→ 黑名单 + LLM prompt 双重识别，直接阻断
- 多症状并行：各症状独立查图谱 → `symptomDeptGraph`

---

## Worker 流水线（路径①③ — registration）

**定位**：确定性挂号执行引擎。不是 Agent，是 LLM Chain — LLM 只做 NLU 前置，之后退场。

```
ScheduleAgentWorker (5 步顺序)
  科室匹配 → 子科室 → 日期解析 → 医生排班 → 号源时段
         │                                    │
         └── 多选项时展示卡片让用户选 ──────────┘
                                               │
PolicyAgentWorker (5 项校验)                    │
  参数完整性 → 登录态 → 就诊卡 → 当日上限 → 重复挂号
         │
         ▼ (用户点击确认)
ExecutionAgentWorker
  再次校验 → 快照一致性 → createRegistration (幂等写)
```

**安全机制**：
- requestId 幂等键：已成功→复用，处理中→拦截，参数不一致→拒绝
- 写操作不自动重试，避免真实二次下单
- 只读工具最多重试 1 次 → 确定性降级
- 确认闭环：只有 `awaitingConfirmation + pendingOrder` 且参数一致才放行
- fail-closed：校验失败立即清除 pendingOrder

---

## ReAct Agent（路径② — medical_qa）

**定位**：纯医学诊断引擎。LLM 全流程决策中枢，自主选择工具、观察结果、决定下一步。已移除全部挂号工具，仅保留 3 个 Neo4j 图谱查询工具。

```
User: "咳嗽，黄痰"
  │
  ▼
┌──────────────────────────────────────┐
│ think: 咳嗽伴黄痰，先查可能疾病        │
│ act:  query_symptom_diseases("咳嗽") │
│ observe: 上感、支气管炎、肺炎          │
│ → 追问：持续多久？有没有发烧？          │
└──────────────────────────────────────┘
         │
         ▼ User: "3周，发烧"
┌──────────────────────────────────────┐
│ think: 3周+发烧，查发烧关联 + 交叉分析  │
│ act:  query_symptom_diseases("发烧") │
│ act:  query_disease_info("支气管炎")  │
│ → 回复：可能疾病 + 推荐科室 + 就医建议   │
└──────────────────────────────────────┘
```

**3 个工具（Neo4j 8807 疾病）**：

| 工具 | 输入 | 返回 |
|------|------|------|
| `query_symptom_diseases` | symptom | 可能的疾病列表（含病因、简介） |
| `query_disease_info` | disease | 完整信息（病因、用药、治疗、预防、饮食、检查） |
| `query_symptom_departments` | symptom | 推荐科室及权重分 |

**路由逻辑**（Java Coordinator）：
- `medical_qa` / `unknown`（有症状无科室）→ ReAct (8002)
- 上一轮走 ReAct 且本轮无明确挂号意图 → 继续 ReAct（多轮延续）
- 挂号意图（registration / query_*）→ Worker 流水线

**降级**：ReAct 不可用 → 回退 NLU 侧静态 Neo4j 问答，不阻断用户体验。

---

## Worker 局限性

Worker 是为**确定性挂号**设计的，以下场景能力不足：

| 局限 | 说明 |
|------|------|
| 无法处理模糊症状 | 依赖 NLU 提取明确科室名，用户只说症状不说科室时无法推进 |
| 不支持多轮追问 | 每次请求独立处理，不根据历史信息追问补充 |
| 不做鉴别诊断 | 不知道症状对应哪些疾病，不会交叉分析多症状 |
| 无知识推理 | 不解释"为什么推荐这个科室"，不提供疾病/用药信息 |
| 5 步固定开销 | 简单场景（"挂口腔科"）也走完整流水线，~2.5s |

## Worker ↔ ReAct 互补

两者不是替代关系，按场景分工：

| 场景 | 引擎 | 原因 |
|------|------|------|
| 明确说"挂XX科" | Worker | 确定性步骤，写操作需安全管控 |
| 只说症状，没提科室 | ReAct | 症状→疾病→科室推理链 |
| 多轮追问诊断 | ReAct | 上下文记忆 + 连续推理 |
| 挂号并问治疗建议 | Worker + NLU Neo4j 问答 | 挂号走 Worker，问答查 Neo4j |
| "XX病吃什么药" | ReAct | 纯医学知识查询，无挂号意图 |
| 报告单拍照 | 报告识别链路 | 独立多模态管线 |

- Worker 管**写**（挂号提交）— 快、稳、可审计
- ReAct 管**想**（症状推理）— 灵活、多轮、有上下文
- NLU 管**分**（意图识别）— 一句决定走哪条路
- Neo4j 管**知**（知识图谱）— 症状/疾病/科室关系，Worker 和 ReAct 共享

---

## 检验报告单识别（路径④）

```
拍照上传 → VL 多模态提取 → 规则模式匹配 → LLM 临床推理 → 返回解读
           (qwen-vl-plus)    (COMBO_RULES)   (qwen-plus)
```

4 步单向流水线：
1. **VL 提取**（~1s）：qwen-vl-plus 看图提取检验指标（item/value/unit/refRange/abnormal）
2. **规则匹配**（0ms）：8 条 COMBO_RULES 硬编码（白细胞↑+CRP↑→细菌感染，转氨酶↑→肝损伤等）
3. **LLM 临床推理**（~8s）：输入异常指标 + 规则结果，LLM 输出可能的临床意义和建议科室
4. **降级兜底**：LLM 不可用 → 规则科室（呼吸内科/感染科等），不返回错误

---

## 安全体系

```
第 1 层：NLU 意图门禁
  - dangerous → 阻断，unsupported → 提示 + 普通挂号入口
  - LLM 低置信度 → 降级规则引擎

第 2 层：Worker 阶段守卫
  - Policy 5 项校验任一失败 → fail-closed，清除 pendingOrder
  - 所有参数从 NLU slots + session memory 取，不信前端

第 3 层：写操作确认 + 幂等
  - requestId 幂等键，写操作不自动重试
  - Payload ↔ pendingOrder 一致性校验，防前端篡改
  - 伪造确认/篡改字段 → 清理待确认态 + 返回 mismatch
```

---

## NLU 配置

```yaml
agent:
  multi:
    model-parser-enabled: true
    model-parser-endpoint: http://127.0.0.1:8001/infer
    model-parser-timeout-millis: 10000
    model-parser-min-confidence: 0.75
    circuit-breaker-failure-threshold: 2
    circuit-breaker-cooldown-millis: 30000
    react-client:
      enabled: true
      endpoint: http://127.0.0.1:8002/react-agent/chat
      timeout-millis: 60000
```

---

## 启动

```
# 0. 准备环境变量与基础服务（MySQL / Redis / Neo4j）
cp .env.example .env
# 编辑 .env 填入 API Key 与小程序/腾讯云密钥后导出环境变量
docker compose up -d

# 1. NLU 意图解析（必须，端口 8001）
cd nlu-service
python server_stdlib.py --port 8001

# 2. ReAct 自主诊断（可选，不可用时自动降级，端口 8002）
cd nlu-service
python react_server.py --port 8002

# 3. Java 后端（端口 8095）
cd patient-wx-api-mysql
mvn spring-boot:run

# 4. 小程序
# HBuilderX 打开 patient-wx
```

---

## 文档索引

| 文档 | 内容 |
| --- | --- |
| `CLAUDE.md` | 项目协作说明、子项目速览、Agent 导航 |
| `docs/agent/multi-agent.md` | 多 Worker 设计与架构 |
| `docs/agent/multi-agent-hardening.md` | 多 Worker 加固（事务、幂等、审计、补偿） |
| `docs/agent/multi-agent-test-cases.md` | 多 Worker 测试用例 |
| `docs/pressure-testing.md` | 压测方案与基线数据 |
| `nlu-service/docs/fine-tune-plan.md` | Qwen + LoRA/QLoRA 微调方案 |
| `nlu-service/docs/inference-acceleration.md` | vLLM / Ollama / 量化推理加速 |
| `nlu-service/scripts/eval_compare.py` | 多 Worker vs ReAct 对比评测 |
| `nlu-service/hospital_nlu/react_agent.py` | ReAct Agent 实现 |
| `nlu-service/hospital_nlu/neo4j.py` | Neo4j 图谱管理器 |
| `patient-wx-api-mysql/.../nlu/ReactAgentClient.java` | Java ReAct HTTP 客户端 |
