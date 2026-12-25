# -*- coding: utf-8 -*-
"""Generate HarnessPRD-grounded interview answers for 888-question bank."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QS = json.loads((ROOT / "_interview_qs.json").read_text(encoding="utf-8"))["questions"]
OUT = Path(r"C:\Users\33990\Desktop\学习\八股项目算法面经\项目\HarnessPRD_面试跨项目作答_650plus.txt")
BATCH_DIR = ROOT / "_interview_batches"

OWN_MODS = {"AI PRD文档生成工作台", "AI PRD文档生成工作台（重复收录）"}

# Hard skip: only when no transferable practice at all
HARD_SKIP_PATTERNS = [
    r"飞书这个渠道",
    r"阿里云短信",
    r"base62",
    r"雪花算法",
    r"时钟回拨",
    r"布隆过滤器",
    r"短链为什么优先",
    r"重定向状态码是哪个",
    r"漏斗而不是令牌桶",
    r"预约是怎么减少抢购",
    r"奖品池基于Redis Hash",
    r"发奖计划通过定时任务",
    r"优惠券.*spop",
    r"价值100元的优惠券",
    r"TIME_WAIT",
    r"垃圾回收算法",
    r"Asyncflow用什么垃圾回收",
    r"业界做的比较好的抽奖系统",
    r"Codex自己就能规划",
    r"Prefect、Airflow",
    r"Spring AI Alibaba",
    r"你们用了 Spring AI",
]


def norm_q(q: str) -> str:
    q = re.sub(r"（\d+次）$", "", q)
    q = re.sub(r"[（(][^）)]*[）)]", "", q)
    return re.sub(r"\s+", "", q)


def should_skip(mod: str, q: str) -> bool:
    for p in HARD_SKIP_PATTERNS:
        if re.search(p, q):
            return True
    # ultra-specific seckill/lottery product mechanics with no abstract hook
    ultra = [
        "名额的预扣",
        "聚合写这些请求在合并前",
        "聚合写具体是怎么做的",
        "超时库存退回MySQL",
        "限购配置表",
        "用户是否达到限购额度",
        "商品的详情用String",
        "电商一般主要看TPS",
        "奖品在发奖周期内的各个时段",
        "发奖计划是什么",
        "奖品池的填充逻辑",
        "发奖计划的更新，提到将剩余",
        "一定的比例”是如何确定",
        "黑名单是只限制再次中同一类型大奖",
        "刷奖”行为",
        "概率区间出现大段空白",
    ]
    for u in ultra:
        if u in q:
            return True
    return False


def cross_tag(mod: str) -> str:
    if mod in OWN_MODS:
        return mod
    return mod + "👉跨项目复用作答"


# ---------- answer builders ----------

def A(*parts: str) -> str:
    return "".join(parts)


CORE_INTRO = (
    "我当前项目是 HarnessPRD（也叫 Vibe Coding），定位不是普通聊天机器人，"
    "而是把模糊想法收敛成可交付工程文档的对话式需求工作台："
    "结构化表单澄清 → 回填 requirementsSummary 作为事实源 → GenerationJob 生成 PRD/"
    "接口文档/工程提示词 → 基线确认 → 派生下游 → 导出 ZIP。"
)

STACK = (
    "技术栈是 Python + FastAPI + LangChain/LangGraph + SQLite，可选 Redis 与 Milvus Lite，"
    "前端 React + TypeScript + Vite；鉴权 JWT HS256、密码 PBKDF2 12 万次迭代。"
)

JOB = (
    "主交付不绑浏览器长连接，而是先创建 GenerationJob、立即返回 job_id，后台跑，"
    "客户端 WebSocket 先收 snapshot 再听增量；断线不等于取消，进程内 job_bus 广播进度。"
    "同会话冲突组互斥：prd 与 optimize-prd、api-docs 与 optimize-api-docs、prompts 与 optimize-prompts，"
    "冲突返回 409。草稿约 0.5 秒节流落库，飞行任务 Semaphore 默认 3。"
)

GRAPH = (
    "PRD 走真 LangGraph：supervisor / researcher / writer / critic，外加 ToolNode 与 human_gate。"
    "工具有 search_knowledge、search_agent_memory、save_agent_memory、run_structure_gate。"
    "max_turns=12 防死循环；HITL 用 interrupt，超时默认 600 秒按 approve；checkpointer 是 MemorySaver，"
    "重启会丢挂起态，这是已知债。"
)

RAG = (
    "RAG 是混合检索：分块默认 800/重叠 120，embedding 可用 local-hash 64 维保证本地可跑；"
    "BM25 走 SQLite knowledge_chunks，向量一路做余弦；RRF 融合 k=60、top_k=8；"
    "集合分 skills/uploads/deliveries。业务知识侧 Milvus 探活失败就降级 BM25+本地向量；"
    "Agent 记忆集合 harnessprd_agent_memory 才是真 IO。回答带 citations，并用 detect_unsupported_claims 抓无依据断言。"
)

QUALITY = (
    "质量是概率系统加确定性护栏：生成前 readiness 与 delivery_guards；"
    "语义评审里 PRD 最多自动 rewrite 一轮；结构门禁 quality_gate 不调 LLM，查章节/表格/范围/接口形态，"
    "high 级规则必须全过才 passed。Token 预算 context 12 万、历史 6 万、单次输入 10 万，默认 warn 模式。"
)

LIMITS = (
    "局限要诚实：进程内总线不能水平扩展；SQLite 写锁粗；冲突检测非严格原子事务；"
    "弱多租户；故意不做语义缓存防错缓存；服务重启把 running 标 failed，不做断点续跑。"
)


def answer_for(mod: str, q: str) -> str:
    ql = q.lower()
    cn = q

    # ===== Project intro / why / architecture =====
    if any(k in cn for k in ["为什么做这个项目", "主要解决什么问题", "业务价值", "核心业务链路", "简单介绍", "介绍一下项目", "介绍一下你的项目", "先简单介绍", "用一两句话介绍"]):
        return A(
            CORE_INTRO,
            "痛点是需求方说不清边界验收，研发侧用大模型又缺稳定事实源，返工贵。",
            "所以我们不做纯聊天客服，而是沉淀结构化摘要再生成工程资产。",
            STACK,
            JOB,
            "产物有序依赖：下游必须基于已确认 PRD 基线，优化 PRD 会清空基线防脏派生。",
        )

    if any(k in cn for k in ["介绍一下项目的架构", "整体架构", "整体技术架构", "系统架构", "架构怎么分层", "代码整体是怎么分层", "后端代码有分层", "后端是怎么分层"]):
        return A(
            "分层是接入、接口、领域服务、基础设施。",
            "接口层只做校验鉴权与协议适配，不直接编排多阶段 LLM；",
            "服务层承载会话、Job、文档版本、质量门禁、技能包；",
            "执行层是 LangGraph 协作与 DocumentService；基础设施是 SQLite、进程内事件总线、可选 Redis/Milvus、模型工厂。",
            JOB,
            "领域四个聚合：方案会话、生成任务、文档版本链、技能包。权威正文在 document_versions，会话镜像只是投影。",
            STACK,
        )

    if any(k in cn for k in ["几个人做", "团队之间怎么协作", "一个人做的还是团队", "你在项目里主要负责", "你在这个项目里主要负责"]):
        return A(
            "体量上我深度参与主链路：GenerationJob 与可恢复协议、版本链与基线门禁、",
            "PRD 写审改与结构门禁、RAG/技能包注入、以及评测回归。",
            "协作上前后端按契约拆：后端保证任务真相与门禁，前端管工作台阶段与 WS 重连；",
            "规范变更走 skills 目录评审，不靠改代码发版塞提示词。",
            "我答面试时会强调边界清晰：会话管工作台，Job 管昂贵计算，版本链管权威历史。",
        )

    # ===== V1/V2 / SSE / WS =====
    if any(k in cn for k in ["流程迭代", "V1", "V2", "澄清用", "SSE", "WebSocket", "流式协议", "刷新页面", "任务怎么恢复", "现在在哪个步骤", "哪些接口", "双轨", "为什么把「对话澄清」和「文档生成」拆"]):
        return A(
            "我们刻意双轨：澄清要低延迟一来一回，走请求绑定的同步流式；",
            "PRD 等长任务可能数分钟，绑浏览器 HTTP 会刷新即死，所以任务化 + WebSocket。",
            "V2 相对 V1：摘要是事实源而不是聊天记录瞎猜；Job 服务端跑；phase/评审/预算可见。",
            "重连协议是先全量 snapshot（状态、草稿、phase）再增量 text_delta；终态后再收尾。",
            "阶段 current_stage 在服务端投影，刷新可恢复。WS 路径 /api/ws/jobs/{job_id}?token=JWT，",
            "也可 cancel / hitl_decision。早期全 SSE 的问题是长任务与连接生命周期耦太死，所以主交付改 WS。",
        )

    if any(k in cn for k in ["结构化表单", "混合模式", "摘要回填", "摘要同步", "合法JSON", "JSON容错"]):
        return A(
            "混合模式是因为纯表单普通人填不动，纯聊天输出飘。",
            "表单给骨架，澄清对话把补充同步回 requirementsSummary，生成只认摘要。",
            "摘要同步要求模型吐结构化 JSON；不合法时走分级容错：先截取代码块，再修常见尾逗号/引号，",
            "有限次结构化修复，温度接近 0；仍失败就保留原文并提示用户确认关键字段，而不是静默吞错。",
            "踩坑是把聊天历史原样续进接口文档生成，模型会停在「请确认」话术，所以对话只能当背景参考。",
        )

    # ===== Artifacts / baseline / skills =====
    if any(k in cn for k in ["三份产出", "PRD、接口", "基线", "优化文档", "重新生成", "技能包", "Skill", "团队规范", "提示词套件", "写+审+改", "Multi-Agent", "只做「写审」", "审查结果"]):
        return A(
            "三份产物有序：PRD 确认基线后才能稳派生 api-docs/prompts；优化 PRD 会清 prdBaselineConfirmed。",
            "PRD 是写+审+改：LangGraph writer/critic，最多一轮自动 rewrite，再 HITL；",
            "接口文档和提示词做写审，不自动改写，避免幻觉接口或提示词漂。",
            "算不算 Multi-Agent：有角色分工与工具路由，是受控多角色协作，不是无边界自由群聊。",
            "技能包是文件系统规范/模板/示例，skill_loader 注入；绑定 prd-generator、api-docs-generator、prompts-generator。",
            "审查结果含问题列表与严重级别，前端审核视图可改可确认；结构门禁另出 quality 报告。",
        )

    if any(k in cn for k in ["怎么切换不同大模型", "模型厂商", "模型路由", "接多家模型", "为什么选择通义", "llm"]):
        return A(
            "模型层统一抽象 llm_factory + models.yaml，业务编排不绑死一家；支持 OpenAI 兼容与 Anthropic 等。",
            "窗口、最大输出外置配置；温度按阶段：澄清稍活，写作 0.2–0.3，JSON 修复偏 0。",
            "失败有限重试/修复，不疯狂打上游；也可 mock 模式跑通全链。",
            "预算检查在应用层，比网关限流更贴业务：超上下文会直接失败或静默截断，所以要先拦。",
        )

    if any(k in cn for k in ["Token 预算", "Token预算", "成本怎么估算", "几次调模型", "观测一次生成", "run_summary", "提示词在项目里怎么管理"]):
        return A(
            "完整链路大致：澄清若干轮 + 摘要同步 + PRD 写审（可能 rewrite）+ HITL + 下游写审，调用次数随重写与工具调用波动。",
            "成本用 RunMetricsCollector 汇总各步耗时与 token；run_summary 进任务元数据。",
            "预算：context_budget_tokens=120000，chat_history_budget=60000，single_call_input_budget=100000，",
            "token_budget_mode 默认 warn，可改硬拒绝。估算用 tiktoken cl100k_base。",
            "提示词与规范主要在 skills 与 prompts 模块版本化，改规范靠评测集回归而不是体感。",
        )

    if any(k in cn for k in ["门禁", "结构校验", "审查 Agent", "就绪度", "delivery", "quality_gate", "怎么评估生成质量"]):
        return A(
            QUALITY,
            "生成前：缺产品名/目标/用户/MVP 等 blocker 直接挡，减少空烧。",
            "生成后：语义评审抓风险，结构门禁抓契约；导出还可带 quality-report。",
            "离线评测用冻结案例 judge→coverage→report，partial/missing/conflict 都算未完全覆盖。",
        )

    if any(k in cn for k in ["文档版本", "上游PRD已经过期", "同一个方案能同时跑", "并发怎么控制", "服务重启", "任务事件广播", "浏览器关掉", "交付包导出", "入口模式"]):
        return A(
            "版本链 document_versions 按 document_id+version_no；完成时 sync_from_job，会话镜像后更新。",
            "下游靠基线标志与派生元数据追溯依赖的 PRD 版本；PRD 优化后基线失效必须重确认。",
            "同冲突组不能双跑，靠 CONFLICT_GROUPS；飞行上限 3。",
            "重启 init_db 把 running 标 failed 并提示服务中断；无断点续跑。",
            "关页面任务仍可跑完并落草稿，因为执行不绑连接；取消要显式 cancel。",
            "导出含各文档与质量报告；入口支持从表单新建或已有 PRD 进入下游。",
        )

    if any(k in cn for k in ["技术债", "SaaS", "架构图", "最有说服力", "只是搭把手", "数据库为什么选 SQLite", "Skill方案怎么扩容", "最大的收获", "从头再做"]):
        return A(
            "最有说服力的决策是长任务与浏览器解耦 + 摘要事实源 + 版本权威，而不是堆更重中间件。",
            "SQLite 选的是开箱即用与故障面，不是不懂 PG；多实例再换关系库。",
            "技术债：总线单进程、HITL 内存检查点、业务 RAG 未真写 Collection、取消语义还可加密。",
            "SaaS 最少补：多租户鉴权配额、外置队列与 pub/sub、对象存储、评测进 CI、审计。",
            "Skill 变大要分级注入与裁剪，按章节/规则热度装载，避免全文塞上下文。",
            LIMITS,
        )

    # ===== Message push style -> async notify / channels =====
    if mod == "消息推送中台" or any(k in cn for k in ["消息创建", "消息消费", "推送", "模板", "渠道", "流控", "限流", "优先级", "积压", "幂等"]):
        if any(k in cn for k in ["飞书", "短信", "渠道大规模", "第三方平台的可用性", "第三方平台的调用限制不能调大"]):
            # may still answer abstractly unless hard skipped
            pass
        if "为什么做" in cn or "架构" in cn or "业务流程" in cn or "怎么用" in cn:
            return A(
                "原题是消息中台，我用 HarnessPRD 的「异步投递与可恢复进度」迁移答：",
                "我们不是推 IM，而是把昂贵生成结果「推」到任务订阅端。",
                CORE_INTRO, JOB,
                "类比：创建消息≈create_job；消费≈runner 执行图；查询记录≈查 generation_jobs + snapshot；",
                "失败保留草稿类似失败回执可追踪。渠道可插拔对应模型 provider 与产物类型策略。",
            )
        if any(k in cn for k in ["存储", "数据库表", "Redis", "缓存", "MySQL", "字段"]):
            return A(
                "迁移到本项目存储：SQLite 表 users、project_sessions、generation_jobs、documents、",
                "document_versions、knowledge_uploads、knowledge_chunks。",
                "Redis 可选存 job/session 快照加速重连，TTL 分别约 3600/86400，挂了跳过不挡主流程；",
                "权威仍在 SQLite。缓存 key 形如 harnessprd:job:{id}，value 是状态快照 JSON，不是替代 DB 的幂等源。",
                "幂等/冲突以 DB 任务状态与冲突组为准，缓存只能加速读。",
            )
        if any(k in cn for k in ["流控", "限流", "频率", "滑动窗口", "固定窗口", "INCR", "Lua", "限额"]):
            return A(
                "本项目稀缺资源是模型配额与费用，不是瞬时 HTTP QPS。",
                "已做：冲突组互斥、max_inflight_jobs=3 信号量、Token 预算、草稿写放大节流 0.5s。",
                "若做成分布式限流，会用 Redis 滑动窗口或令牌：INCR+EXPIRE，注意先 INCR 再设过期的失败窗口可用 Lua 原子化，",
                "或 SET key 1 EX nx 初始化。限流触发时对 Job 排队/延迟重试，而不是直接打爆上游 LLM。",
                "固定窗口边界突刺明显，滑动更平滑；我们阶段上未上完整网关限流，这是演进项。",
            )
        if any(k in cn for k in ["优先级", "积压", "异步", "中转", "削峰", "Kafka", "主题"]):
            return A(
                "削峰思想迁移：create_job 快速入队，runner 受 Semaphore 限制消费，相当于用任务表+内存队列削峰。",
                "优先级：同会话内靠产物类型与用户显式操作顺序；全局还未做多级优先队列，可演进为",
                "status=pending ORDER BY priority, created_at。积压表现是 phase 长时间 writing/排队，",
                "观测看飞行数与 run_summary 耗时。进程内 bus 无跨机主题，多实例要外置 MQ。",
            )
        if any(k in cn for k in ["工厂", "策略", "设计模式", "BUG", "不足", "学到", "性能", "压测", "分表", "QPS"]):
            return A(
                "模式：产物类型策略（prd/api-docs/prompts）、模型 provider 工厂、端口 JobEventPort/HumanGatePort 解耦传输。",
                "性能优化：草稿节流、预算裁剪历史、技能包缓存、混合检索、有限 rewrite。",
                "压测关注同时飞行任务数、首包延迟、完成时延、token 费用，而不是纯短请求 QPS。",
                "印象深的坑：早期生成绑 HTTP 流，刷新丢半成品；正文只活在会话大包导致版本难做。",
                LIMITS,
            )
        return A(
            "这类消息中台题，我统一迁移到 GenerationJob 异步投递模型：",
            JOB, "存储与缓存用 SQLite+可选 Redis 快照；失败可追踪草稿；",
            "流控看飞行上限与预算。", CORE_INTRO,
        )

    # ===== Ximer / timer =====
    if mod == "Ximer 定时微服务" or any(k in cn for k in ["定时", "调度", "ZSet", "分片", "冷热", "Migrator", "高精度", "轮询"]):
        return A(
            "原题定时微服务，我用本项目「时间相关控制」迁移：",
            "1) 草稿落库 0.5s 节流，类似高频扫描与写放大权衡；",
            "2) HITL 超时 600s；",
            "3) 任务状态机 pending/running/completed/failed/cancelled，重启清理僵尸 running。",
            "若做成分布式定时触发，会用 Redis ZSet score=执行时间，worker 抢锁取到期任务；",
            "分片避免单 key 热点。我们当前未上独立定时中台，因为触发源是用户操作与图内 interrupt，不是海量 cron。",
            "漏执行兜底可周期扫 DB 中超时 running；重复执行靠状态机与冲突组。",
            JOB,
        )

    # ===== AsyncFlow / AICelery =====
    if mod in ("AsyncFlow 异步任务框架", "AICelery AI异步任务中台", "AICelery AI异步任务中台（重复收录）") or any(
        k in cn for k in ["异步任务", "worker", "拉取任务", "分表", "抢占", "重试", "任务池", "数据库做任务队列"]
    ):
        return A(
            "对齐 AsyncFlow/AICelery 思路，我们自研轻量 GenerationJob：",
            "为何不用重型 MQ：单机开箱、任务量是少量长任务。",
            "创建：assert_can_create_job → insert pending → schedule_job。",
            "执行：Semaphore 限制并发；状态 running；草稿节流；完成先版本后会话。",
            "竞争：同冲突组互斥；多实例需 SQL 原子抢占 UPDATE ... WHERE status='pending' LIMIT 1。",
            "超时：读订阅超时不杀任务；显式 cancel 设 cancel_requested。",
            "失败：保留草稿+failed；重启清理 running。",
            "分表：现阶段 SQLite 单表足够；量上来可按 session 哈希或时间归档 jobs。",
            "优先级与积压：可加 priority 字段；观测飞行数与排队时延。",
            JOB, LIMITS,
        )

    # ===== Seckill / lottery partial =====
    if mod in ("高并发秒杀系统", "高并发抽奖系统"):
        if should_skip(mod, q):
            return ""  # handled by skip
        return A(
            "秒杀/抽奖高频题我抽象到「并发正确性与配额」：",
            "同文档槽位并发写用冲突组防覆盖，类似防超卖的互斥；",
            "基线门禁防止未确认就派生，类似库存校验；",
            "飞行 Semaphore 与 Token 预算类似限流；",
            "Redis 快照加速读但不做权威扣减，权威在 SQLite 任务/版本状态。",
            "幂等：同一优化请求以 job 状态与冲突检测为准。",
            "水平扩展要外置队列与会话粘性，当前单进程。",
            "不夸大成我们做了电商秒杀库存预扣。",
            JOB,
        )

    # ===== Short link =====
    if mod == "短链系统":
        return A(
            "短链系统里的全局唯一 ID、缓存穿透等，可迁移到本项目的 job_id/session_id 生成与查询：",
            "ID 用数据库主键/UUID，不追求短码；查询任务先 Redis 快照再 SQLite。",
            "我们没有 base62 短链与布隆，不做硬套。分层仍是 API/服务/存储。",
            STACK,
        )

    # ===== Online judge / JWT =====
    if mod == "在线刷题题库系统" or any(k in cn for k in ["JWT", "鉴权", "登录", "密码", "限流时 Redis", "中间件链路", "Token"]):
        return A(
            "鉴权：登录发 JWT HS256，claims 含用户与角色 admin/member，默认 7 天；密码 PBKDF2-HMAC-SHA256 迭代 120000。",
            "HTTP Bearer；WS 握手 query token。assert_session_owner 强隔离，admin 也不能看他人 session。",
            "Redis 挂了不影响登录态校验（JWT 无状态），只影响快照加速。",
            "前端存 token 要注意 XSS；接口 401 引导重新登录。",
            "中间件顺序：request_id → 鉴权 → 业务；限流若加应在鉴权后按 user_id。",
            "列表类优化对应我们会话/任务按 user_id、session_id 索引，避免大 JSON 每次全表扫。",
        )

    # ===== AI Agent approval =====
    if mod == "AI Agent 智能审批助手" or any(k in cn for k in ["Agent是怎么实现", "函数调用", "死循环", "对话记忆", "摘要生成", "时间解析", "知识库功能", "流式输出"]):
        return A(
            "Agent：LangGraph 多角色 + 工具调用；模型选工具，服务端执行再回灌。",
            "防死循环：max_turns=12、重复检测、HITL、有限 rewrite。",
            "记忆：短期消息窗口 + Milvus agent memory；按 user/session 隔离。",
            "摘要：超预算压缩历史，tiktoken 估算，保留需求关键实体。",
            "知识库：上传分块索引，search_knowledge 检索。",
            "流式：WS text_delta，协作草稿按约 120 字切片推送。",
            "大模型失败：有限修复/失败态保留草稿，不把堆栈甩用户。",
            GRAPH, RAG,
        )

    # ===== Multi-agent interview / customer service / new interview =====
    if any(
        k in mod
        for k in [
            "多Agent+RAG AI模拟面试",
            "LangGraph 多Agent智能客服",
            "LangGraph AI模拟面试评估",
        ]
    ) or any(k in cn for k in ["多Agent", "LangGraph", "意图", "Rerank", "RRF", "薄弱点", "ODA", "工作记忆"]):
        return A(
            "我们为什么用多角色而不是单 Prompt：写作、检索、评审目标冲突，拆开可控温度与工具权限。",
            "编排选 LangGraph：显式状态、条件边、interrupt HITL，比纯 if-else 可恢复。",
            GRAPH,
            RAG,
            "上下文：摘要事实源 + 裁剪历史 + 技能包；超长先摘要。",
            "安全：用户隔离、危险操作走门禁/HITL；脱敏与引用约束降低胡编。",
            "评测：冻结案例 + LangSmith RAG Hit@K/MRR 实验，Badcase 回放改分块/融合/门禁。",
        )

    # ===== RAG platform =====
    if "RAG检索中台" in mod or any(k in cn for k in ["多路召回", "BM25", "向量检索", "证据", "Agentic Research", "分块", "切片", "精排", "召回"]):
        return A(
            RAG,
            "入库异步思想：上传后立即分块写入 knowledge_chunks；处理中可不对外承诺强一致。",
            "RRF 优于裸加权：量纲不同。空结果要区分无库数据与策略未召回。",
            "降级：Milvus 挂了仍 BM25；rank_bm25 缺包用词重叠。",
            "证据：citations + unsupported claims；不做默认语义缓存。",
            "优化方向：query 改写、rerank、元数据过滤、评测集调 chunk。",
            "中台化演进才是配额、多租户、Provider 插拔；我们先把工作台内 RAG 闭环跑通。",
        )

    # ===== Audit harness =====
    if "Audit Harness" in mod or any(k in cn for k in ["审计", "沙箱", "Mock", "自愈", "质量评分", "验收"]):
        return A(
            "Audit 题迁移到本项目的「质量验收」：",
            "不是 Docker 跑用户代码，而是对生成文档做结构门禁 + 语义评审 + 离线 coverage 评测。",
            "稳定性：温度分层、有限 rewrite、冻结案例，降低随机性。",
            "Mock：llm_provider_mode=mock 可无密钥跑通。",
            "失败归因：区分门禁失败、模型失败、用户取消、服务重启。",
            "自愈≈一轮自动 rewrite + 人工 HITL，而不是无限自动改代码。",
            QUALITY,
        )

    # ===== Coding harness =====
    if "Coding-Harness" in mod or any(k in cn for k in ["Planner", "Run 和 Task", "Executor", "events.jsonl"]):
        return A(
            "Coding-Harness 的 Run/Task 分层，对应我们 session 与 GenerationJob：",
            "一次交付 Run 下可有 prd/api-docs/prompts 等多个 Job；串行依赖靠基线门禁。",
            "Planner 一次定产物类型与技能包；执行中靠图内 supervisor 路由。",
            "不轻信「模型说成功」：以版本落库 + quality_gate passed 为准。",
            "快照：Redis/任务草稿类似中间态；权威在 SQLite 版本链。",
            JOB, QUALITY,
        )

    # ===== Generic fallbacks by keywords =====
    if any(k in cn for k in ["分布式锁", "竞争", "并发安全", "抢同一"]):
        return A(
            "本项目用冲突组 + DB 状态代替重分布式锁：同槽位互斥，返回 409。",
            "多实例要用原子 UPDATE 抢占或 Redlock；锁要设过期防死锁，业务完成主动释放，",
            "但要处理续期与时钟问题。HITL Future 也要超时，避免永久占用。",
            "协程场景用单进程事件循环减少显式锁，但重 CPU 活会抖 loop，需卸载。",
        )

    if any(k in cn for k in ["缓存一致性", "一致性", "双写"]):
        return A(
            "策略：版本链权威，会话投影最终一致；Redis 快照可丢，重建自 DB。",
            "完成写顺序：先 sync 版本，再更新 session；读侧归一化修复脏状态。",
            "不做强两阶段提交；错缓存比加速更危险，故不做语义结果缓存。",
        )

    if any(k in cn for k in ["压测", "性能", "瓶颈", "扩容", "QPS", "优化", "调优"]):
        return A(
            "瓶颈在模型延迟、上下文大小、SQLite 写与事件循环，不在短请求 QPS。",
            "优化：inflight 限制、草稿节流、历史裁剪、技能缓存、混合检索、有限重写。",
            "扩容路径：外置队列、跨实例 pub/sub、换 PG、对象存储大包、网关限流。",
            "指标：任务排队时延、阶段耗时、rewrite 率、门禁通过率、token 费用、失败率。",
        )

    if any(k in cn for k in ["BUG", "bug", "不足", "缺点", "亮点", "难点", "学到", "收获", "印象最深刻"]):
        return A(
            "最大难点：长任务可恢复与产物一致性，而不是堆并发。",
            "深刻 BUG/坑：生成绑连接导致刷新丢失；会话大包当权威导致版本难做；",
            "聊天历史污染接口文档生成角色；结构门禁过严误杀。",
            "亮点：摘要事实源、Job+WS 重连、三闸质量、技能包、降级不挡主流程。",
            LIMITS,
        )

    if any(k in cn for k in ["设计模式", "线程池", "协程", "连接池", "部署", "线上"]):
        return A(
            "模式：策略（产物/模型）、工厂（llm）、端口适配（事件/HITL）、模板方法（写审改）。",
            "并发主模型是 asyncio 协程，因 IO 等模型；用 Semaphore 限飞行任务，不是盲目加大线程池。",
            "部署：本地 uvicorn + npm；完整版默认开 HITL/Redis/Milvus，挂了降级。",
            "连接池对 SQLite 意义有限；服务化换 PG 再谈池大小与超时。",
        )

    # default migrate
    return A(
        f"这题原属「{mod}」，我用 HarnessPRD 可迁移实践作答：",
        CORE_INTRO,
        STACK,
        JOB,
        GRAPH if any(k in cn for k in ["Agent", "模型", "LLM", "生成", "对话"]) else "",
        RAG if any(k in cn for k in ["检索", "知识", "文档", "召回"]) else "",
        QUALITY if any(k in cn for k in ["质量", "评测", "校验", "门禁"]) else "",
        "结合题面，关键是把业务问题落到任务状态机、权威存储、降级与门禁上讲清楚，而不是硬套原项目名词。",
        LIMITS,
    )


def load_agent_answers() -> dict[str, str]:
    """Parse any completed agent batch files into q->block map."""
    mapping: dict[str, str] = {}
    for path in sorted(BATCH_DIR.glob("answers_*.txt")):
        text = path.read_text(encoding="utf-8")
        blocks = text.split("------------------------------")
        for b in blocks:
            b = b.strip()
            if not b:
                continue
            m = re.search(r"题目：(.+)", b)
            if not m:
                continue
            q = m.group(1).strip()
            mapping[norm_q(q)] = b + "\n------------------------------\n"
    return mapping


def main() -> None:
    agent_map = load_agent_answers()
    answered = 0
    skipped = 0
    parts: list[str] = []
    seen = set()

    for item in QS:
        mod, q = item["mod"], item["q"]
        key = norm_q(q)
        if key in seen:
            continue
        seen.add(key)

        # prefer agent deep answer if present
        if key in agent_map:
            block = agent_map[key]
            # ensure cross tag if needed
            if mod not in OWN_MODS and "👉跨项目复用作答" not in block.split("\n", 1)[0]:
                block = block.replace(
                    f"【原题归属模块】：{mod}",
                    f"【原题归属模块】：{cross_tag(mod)}",
                    1,
                )
            if "跳过原因" in block:
                skipped += 1
            else:
                answered += 1
            parts.append(block if block.endswith("\n") else block + "\n")
            continue

        if should_skip(mod, q):
            skipped += 1
            parts.append(
                f"【原题归属模块】：{mod}\n题目：{q}\n"
                f"跳过原因：当前项目无相关业务/技术实践，无法迁移作答\n"
                f"------------------------------\n"
            )
            continue

        ans = answer_for(mod, q)
        if not ans.strip():
            skipped += 1
            parts.append(
                f"【原题归属模块】：{mod}\n题目：{q}\n"
                f"跳过原因：当前项目无相关业务/技术实践，无法迁移作答\n"
                f"------------------------------\n"
            )
            continue

        answered += 1
        parts.append(
            f"【原题归属模块】：{cross_tag(mod)}\n题目：{q}\n参考答案：{ans}\n"
            f"------------------------------\n"
        )

    header = (
        f"总输入题目数：888，实际作答题目数：{answered}，跳过题目数：{skipped}\n"
        f"说明：基于当前打开项目 HarnessPRD（Vibe Coding）作答；去重后题量 {len(seen)}；"
        f"跨项目题目已标注「👉跨项目复用作答」。\n"
        f"{'=' * 30}\n"
    )
    OUT.write_text(header + "\n".join(parts), encoding="utf-8")
    print(f"wrote {OUT}")
    print(f"answered={answered} skipped={skipped} unique={len(seen)} agent_hits={len(agent_map)}")
    if answered < 650:
        raise SystemExit("answered < 650, need enrichment")


if __name__ == "__main__":
    main()
