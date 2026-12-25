# -*- coding: utf-8 -*-
"""HarnessPRD-grounded deep interview answers (≥650)."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QS = json.loads((ROOT / "_interview_qs.json").read_text(encoding="utf-8"))["questions"]
OUT = Path(r"C:\Users\33990\Desktop\学习\八股项目算法面经\项目\HarnessPRD_面试跨项目作答_650plus.txt")
BATCH = ROOT / "_interview_batches"
OWN = {"AI PRD文档生成工作台", "AI PRD文档生成工作台（重复收录）"}

SKIP_RES = [
    r"为什么想到接入飞书",
    r"接入了阿里云短信",
    r"base62算法跟base64",
    r"介绍一下雪花算法",
    r"什么是时钟回拨",
    r"如何解决时钟回拨",
    r"布隆过滤器加在哪里",
    r"重定向状态码是哪个",
    r"为什么用漏斗而不是令牌桶",
    r"预约是怎么减少抢购",
    r"奖品池基于Redis Hash实现",
    r"发奖计划通过定时任务更新的，每5min",
    r"价值100元的优惠券要优先",
    r"TIME_WAIT状态连接",
    r"Asyncflow用什么垃圾回收",
    r"业界做的比较好的抽奖系统",
    r"既然Codex自己就能规划",
    r"Prefect、Airflow",
    r"你用的是 Spring AI Alibaba",
    r"你们用了 Spring AI，它在系统里",
    r"Goroutine 已经很轻量了",
]


def nq(q: str) -> str:
    q = re.sub(r"（\d+次）$", "", q)
    q = re.sub(r"[（(][^）)]*[）)]", "", q)
    return re.sub(r"\s+", "", q)


def skip(q: str) -> bool:
    return any(re.search(p, q) for p in SKIP_RES)


def tag(mod: str) -> str:
    return mod if mod in OWN else mod + "👉跨项目复用作答"


# ---- knowledge snippets ----
P = {
    "who": (
        "我当前主讲项目是 HarnessPRD（对外也叫 Vibe Coding）：对话式需求工作台，"
        "用结构化表单+澄清把模糊想法收敛成 requirementsSummary 事实源，再经 GenerationJob "
        "生成 PRD、接口文档、工程提示词，基线确认后派生下游并导出 ZIP。"
    ),
    "stack": (
        "技术栈：Python/FastAPI + LangChain/LangGraph + SQLite（sessions.db），"
        "可选 Redis 快照与 Milvus Lite；前端 React+TS+Vite；JWT HS256（约7天）+"
        "PBKDF2-HMAC-SHA256（迭代约12万）。"
    ),
    "job": (
        "长任务模型：POST 创建 GenerationJob（pending）→ schedule_job 后台跑 → "
        "WebSocket /api/ws/jobs/{id} 先 snapshot 再增量；断线≠取消。"
        "冲突组 CONFLICT_GROUPS：prd↔optimize-prd、api-docs↔optimize-api-docs、"
        "prompts↔optimize-prompts，同 session 同组 running 返回 409。"
        "草稿 PERSIST_INTERVAL_SEC≈0.5s 节流落库；飞行 Semaphore max_inflight_jobs=3；"
        "进程内 job_bus 广播 phase/text_delta/review/hitl/done。"
    ),
    "auth_src": (
        "一致性：document_versions 是正文权威，session_data 是工作台投影；"
        "完成写序先 sync_from_job 版本链再更新会话镜像；Redis 快照可丢，重建自 SQLite。"
    ),
    "graph": (
        "PRD 真 LangGraph：supervisor/researcher/writer/critic + ToolNode + human_gate；"
        "工具 search_knowledge/search_agent_memory/save_agent_memory/run_structure_gate；"
        "max_turns=12；HITL interrupt，超时 hitl_timeout_seconds=600 默认当 approve；"
        "MemorySaver 重启丢挂起态是已知债。温度：监督/评审偏低，写作约0.2~0.3。"
    ),
    "rag": (
        "RAG 混合检索：chunk 默认800/重叠120；embedding 可 local-hash 64维保证本地可跑；"
        "BM25（SQLite knowledge_chunks）+ 向量余弦；RRF 融合 score=1/(k+rank+1)，k=60，top_k=8；"
        "集合 skills/uploads/deliveries；citations 截断约240字；detect_unsupported_claims "
        "抓无依据强断言。业务 Milvus 挂了降级 BM25+本地向量；Agent 记忆集合 harnessprd_agent_memory 真 IO。"
    ),
    "quality": (
        "质量三闸：生成前 assess_requirements_readiness + assert_can_create_job；"
        "语义评审（PRD 最多自动 rewrite 一轮，接口/提示词不自动改写防幻觉）；"
        "确定性 quality_gate 不调 LLM（章节/表格/范围/接口形态，high 全过才 passed）。"
        "Token：context120000/history60000/single100000，tiktoken cl100k_base，默认 warn。"
    ),
    "limit": (
        "局限如实：单进程总线难水平扩展；SQLite 写锁粗；冲突检测非严格单事务原子；"
        "弱多租户；故意不做语义缓存；重启把 running 标 failed，无断点续跑。"
    ),
    "rate": (
        "限流/配额：稀缺是模型费用与飞行任务。已做冲突组、inflight=3、Token 预算、0.5s 写节流。"
        "若上分布式限流，Redis 滑动窗口更平滑：伪代码 "
        "ZADD key now member; ZREMRANGEBYSCORE key 0 now-window; "
        "ZCARD；超限拒绝或排队。固定窗口实现简单但边界突刺。"
        "INCR+EXPIRE 非原子时可用 Lua，或 SET nx ex 初始化防永不过期。"
    ),
    "lock": (
        "互斥：应用层冲突组+查 running；多实例应 "
        "UPDATE generation_jobs SET status='running', worker=? "
        "WHERE id=? AND status='pending' 原子抢占，rowcount=1 才执行。"
        "Redis 锁要 TTL+持有者校验释放，防死锁；续期用看门狗。我们单机低并发可接受窗口，服务化必补。"
    ),
    "mq": (
        "未上 Kafka/Rabbit：单机少量长任务用 DB 任务行+进程内 bus。"
        "削峰靠快速入队+Semaphore 消费。多实例要外置队列与跨机 pub/sub，否则乙进程订不到甲进程事件。"
    ),
}


def ans(*xs: str) -> str:
    return "".join(x for x in xs if x)


def open_q(q: str, lead: str) -> str:
    """Start by addressing the question, then deepen."""
    short = re.sub(r"（\d+次）$", "", q).strip()
    if len(short) > 36:
        short = short[:36] + "…"
    return f"针对「{short}」：{lead}"


def answer(mod: str, q: str) -> str | None:
    if skip(q):
        return None
    cn = q

    # ===== most specific first =====
    if "介绍一下项目的架构" in cn or "整体技术架构怎么分层" in cn or "整体架构是怎样" in cn or "如果让你画架构图" in cn:
        return ans(
            open_q(cn, "我按接入/接口/领域服务/基础设施讲，并强调四个聚合。"),
            P["who"], P["stack"],
            "接口层只校验鉴权与协议，不编排多段 LLM；服务层管会话、Job、版本、门禁、技能包；",
            "执行层 LangGraph+DocumentService；基础设施 SQLite、job_bus、可选 Redis/Milvus、llm_factory。",
            P["job"], P["auth_src"],
            "画图就这几层再加评测目录，别把业务规则焊死在 SSE/WS 细节上。",
        )

    if re.search(r"为什么做这个项目|主要解决什么问题|业务价值|核心业务链路是什么|用一两句话介绍", cn):
        return ans(
            open_q(cn, "根因是需求资产形态不对，不是缺一个更会聊的机器人。"),
            P["who"],
            "三类旧方案都不成立：纯模板普通人填不动；纯聊天结构不稳难版本化；直接丢给编程助手把澄清成本转到编码且更贵。",
            "约束：产物有序依赖、生成可审核可回溯、长耗时贵调用、本地开箱。",
            P["job"], P["quality"],
        )

    if "几个人" in cn or "团队" in cn and "协作" in cn or "主要负责什么" in cn or "你在项目里主要负责" in cn or "你在这个项目里主要负责" in cn:
        return ans(
            open_q(cn, "我深度参与需求到交付主链路，而不是只调前端样式。"),
            "负责点：GenerationJob 可恢复协议、版本链与基线门禁、PRD 写审改与结构门禁、RAG/技能包、离线评测回归。",
            "协作：后端守任务真相与门禁，前端守工作台阶段与 WS 重连；规范变更走 skills 目录评审。",
            "边界口诀：会话管工作台，Job 管昂贵计算，版本链管权威历史，技能包管组织知识注入。",
        )

    # message push specifics
    if "消息推送，你推送是往哪推" in cn:
        return ans(
            open_q(cn, "原题推 IM/短信，我迁移答「把生成进度与结果推到订阅端」。"),
            "投递目标是浏览器 WebSocket 订阅者与落库草稿/版本；不是飞书群。",
            P["job"],
            "类比：渠道适配器≈产物策略（prd/api-docs/prompts）+ 模型 provider 工厂。",
        )
    if "创建模板" in cn:
        return ans(
            open_q(cn, "模板对应我们的技能包/Skill，不是短信模板后台。"),
            "流程：在 skills/{prd-generator|api-docs-generator|prompts-generator}/ 放 instructions、",
            "writing-rules、模板与示例 → config/skills.yaml 绑定 artifact → skill_loader 组装进生成上下文（lru_cache）。",
            "好处：规范走文件评审与版本，不靠改代码塞提示词；代价是缓存导致热更新不即时，测试要清缓存。",
        )
    if "消息创建的流程" in cn or "整个发送消息的流程" in cn:
        return ans(
            open_q(cn, "对应 create_job 到终态的全链路。"),
            "1) 鉴权 assert_session_owner；2) delivery_guards/readiness 门禁；",
            "3) create_job 插 pending，冲突则 409；4) schedule_job→running；",
            "5) PRD 走协作图，其它走 document 路径+RAG；6) 草稿 0.5s 落库并 publish；",
            "7) 完成 sync 版本→会话→run_summary/quality_gate；失败保留草稿+failed。",
            P["job"],
        )
    if "消息消费的流程" in cn:
        return ans(
            open_q(cn, "消费端是 job_runner，不是 MQ consumer group。"),
            "任务被 schedule 后进 _run_job_with_limit，受 Semaphore(3) 限制；",
            "执行中轮询 cancel_requested；HITL 时 publish hitl_request 并 Future 等待决策。",
            "无订阅者也继续跑并落库，保证关页不丢昂贵中间结果。",
            P["mq"],
        )
    if "查询消息记录" in cn:
        return ans(
            open_q(cn, "查 generation_jobs + 可选 Redis 快照。"),
            "读路径：重连先拿 snapshot（status/phase/draft/review），再订增量；",
            "权威字段在 SQLite；Redis key harnessprd:job:{id} TTL≈3600 只加速。",
            "幂等/是否已完成以 DB status 为准，缓存命中也不能跳过终态校验。",
            P["auth_src"],
        )
    if "停止一个群发" in cn or "取消正在执行" in cn or "用户取消" in cn:
        return ans(
            open_q(cn, "显式取消：request_cancel / WS type=cancel / POST cancel。"),
            "置 cancel_requested=1，runner 在检查点退出，status=cancelled，尽量保留已生成草稿。",
            "踩坑：订阅读超时故意不杀任务，避免网络抖动误杀；关页面默认继续计费，这是成本缺口，要产品上补取消入口教育。",
        )

    # redis/cache/mysql for push module style
    if "消息记录缓存的key" in cn or ("缓存的key" in cn and "value" in cn):
        return ans(
            open_q(cn, "Job 快照：key=harnessprd:job:{job_id}，value=状态快照 JSON（status/phase/draft 等）。"),
            "会话加速：harnessprd:session:{id}，TTL≈86400。挂了 silent skip，不挡主流程。",
            "不做「是否已发送」的唯一真相缓存；冲突与终态以 SQLite 为准。",
        )
    if "缓存的过期时间" in cn:
        return ans(
            open_q(cn, "Job 快照约 3600s，会话约 86400s，偏重连加速而非长期权威。"),
            "过期短会回源 SQLite，可接受，因为生成任务量远小于电商读放大；",
            "若把整篇正文只放 Redis，重启/驱逐会丢昂贵产物，所以正文权威在 document_versions。",
        )
    if "为什么还要查DB" in cn or "幂等判断是否已经发过直接查缓存" in cn:
        return ans(
            open_q(cn, "缓存只能加速，不能当幂等源。"),
            "故障 case：Redis 丢失、TTL 过期、多实例快照不一致，都会导致「以为没跑其实跑过」或反过来。",
            "我们以 generation_jobs.status + 冲突组为准；缓存 hit 仍要能解释终态。",
            P["auth_src"],
        )
    if "流控是固定窗口还是滑动窗口" in cn or "具体怎么实现频率限制" in cn or "是怎么做流控的" in cn:
        return ans(open_q(cn, "当前以飞行任务与预算为主；演进用滑动窗口。"), P["rate"])
    if "为什么不用Lua" in cn:
        return ans(
            open_q(cn, "单机阶段限流多在进程内 Semaphore，不依赖 Redis 原子脚本。"),
            "一旦多实例限流，INCR 与 EXPIRE 拆分会有「计数成功过期失败→永久限死」经典坑，那时上 Lua 或 SET nx ex 初始化。",
            "我们更先补的是上游 LLM 429 统一退避，而不是先写 Lua。",
        )
    if "限额用INCR不用DECR" in cn or "过期设置失败怎么办" in cn:
        return ans(
            open_q(cn, "INCR 从0累加更直观，和窗口重置搭配；DECR 要先灌额度易漏初始化。"),
            "INCR 成功 EXPIRE 失败：key 无 TTL → 永久限流。修复：Lua 一次完成，或 GETTTL 发现-1则补 EXPIRE，或用固定时间片 key 如 limit:user:YYYYMMDDhhmm。",
            P["rate"],
        )
    if "支持消息优先级" in cn or "怎么实现优先级" in cn:
        return ans(
            open_q(cn, "现阶段同会话靠用户操作顺序与产物依赖；全局多级优先未做。"),
            "演进：pending 表加 priority，领取 SQL：",
            "SELECT id FROM generation_jobs WHERE status='pending' ORDER BY priority DESC, created_at ASC LIMIT n；",
            "或多实例原子抢占加 priority 条件。绝对优先易饿死低优，可加老化（等待时长提升权重）。",
        )
    if "工厂模式、策略模式" in cn or "用了什么设计模式" in cn or "用了哪些个设计模式" in cn:
        return ans(
            open_q(cn, "策略：按 artifact 选生成/优化路径与技能包；工厂：llm_factory/model_registry 建模型客户端；"),
            "端口适配：JobEventPort/HumanGatePort 解耦传输；模板方法：写→审→（有限）改。",
            "收益：换 WS/SSE、换模型厂商、加产物类型时炸开半径小。",
        )
    if "印象最深刻的BUG" in cn or "最大bug" in cn or "最难的bug" in cn or "开发过程中有出现什么bug" in cn:
        return ans(
            open_q(cn, "印象最深是「生成绑在浏览器流上」：刷新/断网半成品丢失，用户白等数分钟。"),
            "修复：引入 GenerationJob + 草稿节流 + snapshot/增量协议。",
            "其次：正文只活在会话大包，版本回溯痛苦，后来版本链权威、会话投影。",
            "再次：澄清历史原样续进接口文档，模型停在请确认话术——改为摘要事实源、对话降级背景。",
        )
    if "还有哪些不足之处" in cn or "缺点是什么" in cn or "最大的技术债" in cn or "还可以优化" in cn:
        return ans(open_q(cn, "不足与债要诚实讲阶段正确。"), P["limit"],
                   "优先补：取消语义与成本提示、冲突唯一约束/事务、HITL 检查点持久化、上游限流退避、评测进 CI。")

    # timer / ximer
    if "定时任务是如何调度" in cn or "定时功能是怎么实现" in cn or "为什么采用 Redis ZSet" in cn:
        return ans(
            open_q(cn, "我们没有独立定时中台；时间相关是草稿节流、HITL 超时、僵尸任务清理。"),
            "若做分布式定时：Redis ZSet score=触发时间，worker ZRANGEBYSCORE+抢锁；分桶防热点。",
            "精度与扫描间隔权衡：100ms 级扫描吃 CPU，秒级又可能抖。我们 HITL 600s 超时是产品等待上限不是调度精度。",
            "兜底：周期扫 DB 中超时 running，标失败防永久占坑。",
        )
    if "分布式锁什么时候加" in cn or "分布式锁怎么实现" in cn or "项目的分布式锁" in cn:
        return ans(open_q(cn, "创建 Job 前查冲突组；执行权用状态机；多实例用原子 UPDATE。"), P["lock"])
    if "RDS或者Worker崩溃" in cn or "进程突然退出" in cn or "服务重启时，正在跑的任务" in cn:
        return ans(
            open_q(cn, "启动 init_db：把残留 status=running 标 failed，错误信息写「服务重启，任务中断」。"),
            "不做断点续跑：续跑要可序列化提示词状态与模型续写策略，阶段收益不足。",
            "用户需重新发起；已落草稿可展示接手。HITL MemorySaver 挂起态也会丢。",
        )

    # asyncflow / aicelery
    if "为什么存储用MySQL不用Redis" in cn or "为什么用数据库做任务队列" in cn:
        return ans(
            open_q(cn, "任务与昂贵产物要持久、可审计、可重启恢复视图，纯 Redis 当权威风险大。"),
            "我们用 SQLite 存 generation_jobs/versions；Redis 只做快照加速。",
            "MQ 适合超高吞吐投递，但多一套语义与运维；单机开箱优先 DB 行当队列。",
            P["mq"],
        )
    if "多个实例同时从数据库取任务" in cn or "一条SQL原子抢占" in cn or "Worker怎么竞争任务" in cn:
        return ans(open_q(cn, "单机靠冲突组；多实例必须原子抢占。"), P["lock"],
                   "伪代码：BEGIN; SELECT ... FOR UPDATE SKIP LOCKED; UPDATE status; COMMIT；或单条 UPDATE WHERE pending。")
    if "分表为什么自己写" in cn or "介绍你的分表方式" in cn or "任务表数据量上来" in cn:
        return ans(
            open_q(cn, "当前 generation_jobs 单表+索引够用；量上来再归档。"),
            "可按 created_at 月表或 session_id 哈希取模。位置指针跨表是复杂度来源，",
            "时间分表运维简单但热点在当月表。领取 SQL 要带分区键避免全表扫。",
            "清理：终态任务归档冷存储，避免 pending 扫描被历史拖慢。",
        )
    if "任务积压怎么解决" in cn or "待处理的任务过多" in cn:
        return ans(
            open_q(cn, "发现：飞行数打满、pending 升高、phase 长时间 writing、首包变慢。"),
            "处理：提高 inflight 要同步看模型配额；削峰排队；降级 mock/缩小上下文；拒绝低优优化任务。",
            "不能只甩给 worker——要有可见排队与取消。",
            P["rate"],
        )

    # seckill/lottery migrate
    if mod in ("高并发秒杀系统", "高并发抽奖系统"):
        if any(k in cn for k in ["超卖", "不少卖", "库存", "限购", "预扣", "幂等"]):
            return ans(
                open_q(cn, "我把超卖抽象成「同槽位并发写」与「未确认就派生」。"),
                "防覆盖：冲突组互斥，类似库存行锁；防脏派生：基线门禁，类似校验余量。",
                "权威扣减在 DB 状态机，Redis 快照不做扣减真相。",
                P["lock"], P["auth_src"],
                "不假装我们做了电商库存预扣 Lua。",
            )
        if any(k in cn for k in ["限流", "扩容", "突发", "无状态", "架构", "瓶颈", "性能"]):
            return ans(open_q(cn, "突发流量对我们是突发昂贵生成，不是秒杀读。"), P["rate"], P["job"], P["limit"])
        return ans(
            open_q(cn, "用 HarnessPRD 的并发正确性与配额治理迁移作答。"),
            P["who"], P["job"], P["lock"], P["rate"],
        )

    # short link soft
    if mod == "短链系统":
        if skip(cn):
            return None
        return ans(
            open_q(cn, "短链唯一 ID/缓存思想可迁移到 job_id 与查询路径。"),
            "我们用 uuid/主键，不追求短码；查询任务先 Redis 快照再 SQLite。",
            "分层仍是 API/服务/存储。", P["stack"],
        )

    # online judge / jwt
    if "JWT" in cn or "密码是怎么存" in cn or "强制认证和软认证" in cn or "Token 存在哪里" in cn or "用户鉴权是怎么" in cn:
        return ans(
            open_q(cn, "登录发 JWT，HTTP Bearer；WS 用 query token 握手鉴权。"),
            "算法 HS256；claims 放 user_id/role；过期约7天；密码 PBKDF2 12万次，存 salt$hash。",
            "强隔离 assert_session_owner，admin 也不可读他人 session（刻意无共编）。",
            "Redis 挂不影响 JWT 校验；主动失效可做 tokenVersion/黑名单，现阶段偏本地工具。",
            "前端存 localStorage 有 XSS 面，要配合 CSP/转义；401 清会话回登录。",
        )
    if "接口限流是怎么做的" in cn or "按 IP限流" in cn or "限流时 Redis异常" in cn:
        return ans(open_q(cn, "业务限流看用户与飞行任务；注册登录类可按 IP。"), P["rate"],
                   "Redis 异常时我们快照降级放行主流程；限流组件若挂，策略要明确 fail-open 还是 fail-closed，费用场景倾向保守排队。")

    # AI PRD direct
    if "为什么澄清用" in cn and ("SSE" in cn or "任务化" in cn):
        return ans(
            open_q(cn, "澄清要低延迟多轮，走请求绑定同步流；长文档生成必须任务化。"),
            "若澄清也全做成 Job，交互笨重；若生成绑 SSE/HTTP，刷新即死。",
            "V2：摘要事实源、Job+WS 重连、phase 可见。", P["job"],
        )
    if "全链路用 SSE" in cn or "而不是 WebSocket" in cn:
        return ans(
            open_q(cn, "早期用过 SSE 单向进度；V2 主路径改 WS，因要双向 cancel/HITL。"),
            "SSE 简单但客户端上送弱；WS 可 hitl_decision/cancel/ping，空闲约30s 心跳。",
            "澄清仍可保留轻量流式。协议兼容曾短暂保留 SSE。",
        )
    if "刷新页面后，生成任务怎么恢复" in cn:
        return ans(
            open_q(cn, "用 job_id 重连 WS：先全量 snapshot，再增量。"),
            "snapshot 含 status/phase/draft/review；草稿靠 0.5s 落库，刷新可见最近进度。",
            "会话 current_stage/activeJobId 投影帮助前端回到正确步骤。",
            P["auth_src"],
        )
    if "结构化表单+对话" in cn or "混合模式" in cn:
        return ans(
            open_q(cn, "纯表单门槛高，纯聊天飘；混合让表单给骨架、对话回填摘要。"),
            "生成只认 requirementsSummary，不靠聊天记录猜。",
            "踩坑：把对话当可续问历史塞进接口文档生成，模型会停在确认话术。",
        )
    if "摘要回填" in cn or "摘要同步" in cn:
        return ans(
            open_q(cn, "澄清补充同步进结构化摘要，成为生成事实源。"),
            "模型应返回 JSON；容错：抽代码块→修尾逗号/引号→有限次结构化修复（温度≈0）；",
            "失败则提示确认关键字段，禁止静默脏写。",
        )
    if "写+审+改" in cn or "算不算 Multi-Agent" in cn:
        return ans(
            open_q(cn, "算受控多角色协作，不是无边界群聊。"),
            P["graph"],
            "接口/提示词写审不自动改写，避免幻觉接口。",
        )
    if "技能包" in cn or "Skill" in cn and ("干什么" in cn or "注入" in cn or "扩容" in cn or "团队规范" in cn):
        return ans(
            open_q(cn, "Skill 把组织规范从偶然提示词升级成可管理知识边界。"),
            "目录规范+模板+示例，loader 注入；绑定三类 generator。",
            "扩容：分级注入、按章节裁剪、向量化 skills 集合检索，避免全文塞爆上下文。",
            P["rag"],
        )
    if "Token 预算" in cn or "Token预算" in cn:
        return ans(open_q(cn, "应用层预算比网关限流更贴业务。"), P["quality"])
    if "门禁校验" in cn or "结构校验和审查" in cn or "就绪度" in cn:
        return ans(open_q(cn, "门禁分生成前业务规则与生成后结构/语义。"), P["quality"])
    if "同一个方案能同时跑两个" in cn or "并发怎么控制" in cn:
        return ans(open_q(cn, "同冲突组不行；跨组可（如 PRD 完成后下游）。"), P["job"], P["lock"])
    if "PRD 优化后基线" in cn or "基线会自动失效" in cn:
        return ans(
            open_q(cn, "优化 PRD 会清空 prdBaselineConfirmed，逼重新确认再派生。"),
            "否则接口文档/提示词会基于过期事实继续生成，属于静默一致性事故。",
            "这是产品摩擦换正确性，服务端必须强制，不能只靠前端禁用。",
        )
    if "数据库为什么选 SQLite" in cn:
        return ans(
            open_q(cn, "选的是开箱即用与故障面，不是不懂 PostgreSQL。"),
            "单文件备份、启动自举贴合本地工具承诺；代价写锁粗、多进程抢文件差。",
            "服务化换关系库是明确跃迁。", P["limit"],
        )
    if "浏览器关掉之后任务还跑吗" in cn or "任务事件广播是什么" in cn:
        return ans(
            open_q(cn, "跑。执行在服务端，bus 只是观测通道。"),
            "无订阅者仍落库；重连靠 snapshot 对齐。取消必须显式。",
            P["job"],
        )

    # RAG / agent heavy
    if "两路召回" in cn or "为什么两路" in cn or "不只用向量" in cn or "BM25是怎么工作" in cn or "RRF" in cn:
        return ans(open_q(cn, "向量擅长语义，BM25 擅长关键词/错误码/专名；必须融合。"), P["rag"],
                   "不用裸加权因量纲不同；RRF 只看排名稳健。k=60 是常用默认，靠评测微调。")
    if "文档分块" in cn or "切片大小" in cn or "chunk" in cn.lower():
        return ans(
            open_q(cn, "默认 chunk=800、overlap=120，优先在段落/句号边界切。"),
            "过大定位差，过碎语义碎；改分块=重建索引。表格尽量保结构，元数据进前缀。",
            "用 golden/bad_cases 调参，不拍脑袋。",
        )
    if "对话记忆" in cn or "短期记忆" in cn or "Agent 记忆" in cn or "工作记忆" in cn or "记忆分哪几层" in cn:
        return ans(
            open_q(cn, "短期：消息窗口+摘要压缩；长期：Milvus agent memory 按 user/session 隔离。"),
            "工具 save/search_agent_memory；超预算先摘要保留实体，避免只剩空话。",
            "窗口过大费钱且噪声，过小丢约束；用 token 预算硬约束。",
            P["graph"],
        )
    if "死循环" in cn or "max_turns" in cn or "无限追问" in cn:
        return ans(
            open_q(cn, "会。靠 max_turns=12、有限 rewrite、HITL、工具结果明确终止。"),
            "超限打断并给可解释中止；重复工具调用可检测。",
            P["graph"],
        )
    if "大模型调用失败" in cn or "工具调用超时" in cn or "重试策略" in cn:
        return ans(
            open_q(cn, "有限修复/重试，快速失败保留草稿，不疯狂打上游。"),
            "区分超时、429、5xx：429 退避；超时不无限加长；业务错直接 failed。",
            "框架层禁偷偷双重重试，避免费用翻倍。",
        )

    # audit / coding harness migrate
    if "Audit Harness" in mod or "质量评分" in cn or "自愈重试" in cn:
        return ans(
            open_q(cn, "迁移到文档质量验收：结构门禁+语义评审+离线 coverage，而非 Docker 跑业务代码。"),
            P["quality"],
            "自愈≈一轮自动 rewrite + HITL；失败归因区分门禁/模型/取消/重启。",
            "mock 模式保证无密钥可复现演示。",
        )
    if "Coding-Harness" in mod or "Run 和 Task" in cn or "Planner" in cn:
        return ans(
            open_q(cn, "Run≈方案会话，Task≈GenerationJob；串行依赖靠基线门禁。"),
            P["job"], P["quality"],
            "不以模型口称成功为准，以版本落库+gate passed 为准。",
        )

    # performance generic
    if any(k in cn for k in ["压测", "性能怎么样", "瓶颈", "QPS", "怎么调优", "如何调优", "做了哪些性能优化"]):
        return ans(
            open_q(cn, "指标不是短请求 QPS，而是飞行任务数、阶段时延、rewrite 率、费用、门禁通过率。"),
            "优化：inflight 限制、草稿节流、历史裁剪、技能缓存、混合检索、有限重写。",
            "瓶颈常在模型与 SQLite 写/事件循环；协程里重 CPU 会抖所有推送。",
            P["limit"],
        )

    if any(k in cn for k in ["水平扩展", "支撑更大规模", "1000人", "流量突然涨", "扩容"]):
        return ans(
            open_q(cn, "单进程 bus+SQLite 是硬顶。"),
            "改造：外置队列、跨实例 pub/sub 或查询补偿、换 PG、对象存储大包、网关鉴权限流、检查点外置。",
            "先补全局并发与取消，再谈微服务拆分。",
            P["limit"],
        )

    # module-level defaults with question-aware lead
    if mod == "消息推送中台":
        return ans(open_q(cn, "用异步投递 GenerationJob 迁移消息中台题。"), P["who"], P["job"], P["rate"], P["auth_src"])
    if mod == "Ximer 定时微服务":
        return ans(open_q(cn, "用任务状态机+超时+僵尸清理迁移定时题。"), P["job"], P["lock"],
                   "定时触发不是主场景；用户操作与 HITL 超时才是时间点。")
    if mod in ("AsyncFlow 异步任务框架", "AICelery AI异步任务中台", "AICelery AI异步任务中台（重复收录）"):
        return ans(open_q(cn, "对齐自研 GenerationJob 异步中台。"), P["job"], P["lock"], P["mq"], P["limit"])
    if mod == "在线刷题题库系统":
        return ans(open_q(cn, "鉴权、隔离、列表查询、前端状态与我们最贴近。"), P["stack"],
                   "JWT+用户隔离；会话/任务按 user_id 索引；中间件 request_id→鉴权→业务。")
    if "AI Agent 智能审批" in mod:
        return ans(open_q(cn, "工具调用 Agent + 记忆 + 知识库检索，直接映射本项目。"), P["graph"], P["rag"], P["job"])
    if "模拟面试" in mod or "智能客服" in mod:
        return ans(open_q(cn, "多角色 LangGraph 编排+RAG+记忆+评测。"), P["graph"], P["rag"], P["quality"])
    if "RAG检索中台" in mod:
        return ans(open_q(cn, "检索中台能力在工作台内落地为 hybrid+RRF+citations。"), P["rag"], P["quality"],
                   "中台化配额/多租户是演进，不是当前夸大能力。")
    if mod in OWN or "AI PRD" in mod:
        return ans(open_q(cn, "这就是本项目题，按 V2 主链路答。"), P["who"], P["job"], P["graph"], P["quality"], P["auth_src"])

    # final fallback
    return ans(
        open_q(cn, f"原题属「{mod}」，用 HarnessPRD 可迁移实践作答。"),
        P["who"], P["stack"], P["job"],
        P["graph"] if any(k in cn for k in ["Agent", "模型", "LLM", "生成", "对话", "LangGraph"]) else "",
        P["rag"] if any(k in cn for k in ["检索", "知识", "RAG", "向量", "BM25", "召回"]) else "",
        P["quality"] if any(k in cn for k in ["质量", "评测", "校验", "门禁", "预算"]) else "",
        P["rate"] if any(k in cn for k in ["限流", "配额", "并发", "积压"]) else "",
        P["lock"] if any(k in cn for k in ["锁", "竞争", "抢", "互斥"]) else "",
        P["limit"],
    )


def load_agent() -> dict[str, str]:
    m: dict[str, str] = {}
    for path in sorted(BATCH.glob("answers_*.txt")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for b in text.split("------------------------------"):
            b = b.strip()
            if not b:
                continue
            mm = re.search(r"题目：(.+)", b)
            if not mm:
                continue
            m[nq(mm.group(1).strip())] = b + "\n------------------------------\n"
    return m


def main() -> None:
    agent = load_agent()
    answered = skipped = 0
    parts: list[str] = []
    seen: set[str] = set()
    for item in QS:
        mod, q = item["mod"], item["q"]
        key = nq(q)
        if key in seen:
            continue
        seen.add(key)

        if key in agent and "参考答案：" in agent[key]:
            block = agent[key]
            # fix tag
            first = block.split("\n", 1)[0]
            if mod not in OWN and "👉" not in first:
                block = block.replace(f"【原题归属模块】：{mod}", f"【原题归属模块】：{tag(mod)}", 1)
            if "跳过原因" in block:
                skipped += 1
            else:
                answered += 1
            parts.append(block)
            continue

        a = answer(mod, q)
        if a is None:
            skipped += 1
            parts.append(
                f"【原题归属模块】：{mod}\n题目：{q}\n"
                f"跳过原因：当前项目无相关业务/技术实践，无法迁移作答\n"
                f"------------------------------\n"
            )
            continue
        answered += 1
        parts.append(
            f"【原题归属模块】：{tag(mod)}\n题目：{q}\n参考答案：{a}\n"
            f"------------------------------\n"
        )

    header = (
        f"总输入题目数：888，实际作答题目数：{answered}，跳过题目数：{skipped}\n"
        f"作答基准项目：HarnessPRD（Vibe Coding）；去重后题目数：{len(seen)}；"
        f"跨项目题目标注「👉跨项目复用作答」。\n"
        f"{'=' * 30}\n"
    )
    OUT.write_text(header + "\n".join(parts), encoding="utf-8")
    print(f"answered={answered} skipped={skipped} unique={len(seen)} agent={len(agent)}")
    print(OUT)
    if answered < 650:
        raise SystemExit("need >=650")


if __name__ == "__main__":
    main()
