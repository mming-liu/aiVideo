"""Step01 outline 拆分件：提示词资产：OUTLINE_PROMPT/反馈文案块/fix 能力声明/混合模式提示块。

R4-2.3（2026-12-06）：自 `step01_script_gen/outline.py` 逐字节搬入，
纯结构拆分、业务语义零改动；公开名经 `outline.py` 门面 re-export，
门面中介名经调用期 `import step01_script_gen.outline as _o` 保持 patch 语义。
"""
from __future__ import annotations

from __future__ import annotations



import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

#: 呈现协议的常量与 codec（**单一事实源**在 `shared/presentation_contract.py`）——
#: 这里只 import 名字，不复制取值。
from step01_script_gen.plan_feasibility import (source_norm_note)





OUTLINE_PROMPT = """
阅读以下小说原文，生成章节大纲，供后续分镜生成参考。

# 小说原文
{novel_text}

# 输出格式
只输出纯JSON，格式如下：
{{
  "main_events": ["主要事件1", "主要事件2", ...],
  "characters": ["出场角色1", "角色2", ...],
  "emotional_arc": "本章情绪弧线（如：平静→惊疑→爆发→余波）",
  "climax": "本章高潮事件（冲突/转折点）",
  "end_hook": "结尾钩子（吸引观众看下一集）",
  "hook_spoken": ["钩子里必须由角色说出口的那句逐字台词（没有就给空数组 []）"],
  "hook_carrier": "B9/台词4（hook_spoken 每一句的承载节拍；没有就给空串）",
  "key_scenes": ["关键场景1", "场景2", ...],
  "required_facts": ["事实A｜原文证据：“原文原句”｜承载：B2/台词1",
                     "事实B｜原文证据：“原文原句”｜承载：B7/画面"],
  "background_facts": ["f02"],
  "causal_chain": ["起因→行动→结果→悬念"],
  "character_motives": ["角色：想做什么；为什么；原文证据：..."],
  "shot_beats": ["节拍：...｜本镜信息目的：...｜原文依据：...｜载体：台词k 或 旁白k 或 画面"],
  "dialogue_lines": ["逐字台词1（原文原话）", "逐字台词2"],
  "narration_lines": [{{"text": "<原文里的叙述原句，逐字照抄>",
                      "source": "<这句旁白出自的那一句原文，逐字照抄，且包含上面的正文>",
                      "fact_refs": [1]}}],
  "omittable": ["可省略内容1", "..."],
  "time_budget": "对白/动作/反应的大致分配（不必报精确秒数）"
}}

# 规则
- main_events: 按时间顺序列出 3-6 个主要事件，覆盖全章 = **本集的事件顺序**
- required_facts: **必保留事实**（"必保留"的唯一清单），不得省略，必须附原文证据；
  **一条事实只写一件事**（一个命题）：身份、年龄、来历、继业、功名等要**各自成条**，
  不要把几件事并成一条；该条的「原文证据」必须**覆盖这条的全部内容**（引文覆盖不到的
  部分，没有任何机制能证明它被承载）。
  **「原文证据」还必须是一段连续原文**：不得用「……」跳过中间叙述。逐字承载（台词/旁白）
  只能取一段连续原文，把两段相隔很远的话用省略号拼成一条事实，无论改哪条旁白都只能
  覆盖一半，而事实登记后被冻结、修订层改不了，整章会停在计划层。一条事实横跨两段
  不连续原文时，就**各自另立一条事实**——每条只引用一段连续原文、各自声明承载。
  **主张要写成原文直接成立的核心事实，不绑非必要的修辞限定词**：尤其别把「若非…也不会…」
  「险些…」这类假设/反事实句里的字面限定抄进主张——证据句含否定/条件词时，主张只保留
  上下文确已成立的核心判断（例：证据是「若非如此，他也不会花重金买下」，主张写「她是他
  花重金买来的」即可，不要写成带具体价码的强断言）。核验按主张逐项判，多抄一个限定就多
  一处 `fact_basis_invalid`，而修订额度是有限的。
  **主张里不得出现原文证据里没有的细节**（2026-11-15 实测 run 20261115T131952d 终局）：
  凶器/器物名、时间先后、因果关系都要以证据句为准——证据只写「一道寒光一闪」就**不许**
  主张写「用短刀刺进」（凶器是脑补）；两件事原文没明说先后/因果就**不许**用「便/于是/
  接着」连成一句（「三年孝期刚过**便**考中秀才」的「便」是原文没有的因果）。拿不准就
  写证据句直接支撑的那个弱断言，核验按「原文是否支持主张」逐项判，超出的每个细节都是
  一处 partial 终局阻断。
  **规格类信息必须独立成条**：尺寸、数量、容量、方位等会进入画面的硬规格
  （如船宽、载客人数、行程距离），须各自登记为独立事实、附原文证据并绑
  fact_refs——同一实体全章只有一个值，禁止在不同节拍里出现互相冲突的规格。
  **每条还要声明承载**（写在条目末尾）：`｜承载：B节拍号/台词k` = 由第 k 句选用台词说出口，
  `｜承载：B节拍号/画面` = 由该节拍的**画面**演出。承载必须是**真的演出这条事实**的那条节拍：
  代码会拿这条事实（含原文证据）与承载节拍的**正文**（镜头真的拍什么）或**选用台词**比对；
  **承载必须能完整表达这条事实的「原文证据」**——逐句都要表达得到。表达不了（原文那句太长、
  一镜说不完，或画面拍不出来）就**各自另立一条事实**，别硬挂一条只说得出一半的载体。
  ——① 只把事实引文抄进节拍的「原文依据」**不算**演出；② 只在「本镜信息目的」里写上这条
  事实、**正文里没有人名/地点/动作等要素**，也**不算**演出（声明不能自证），会被拒收。
  画面承载的节拍必须标「载体：画面」，台词承载的节拍必须标「载体：台词k」。
  **交代类事实**（人物身份/年龄/来历）的合法出路只有三条：① 把它写进某条节拍的**正文**
  （让镜头真的拍出来）；② 在 `dialogue_lines` 里选一句**人物台词**把它说出口
  （逐字来自原文；**旁白/叙述句不算台词**，不得把叙述文字改标成台词），并按编号声明承载；
  ③ 本集确实拍不出也说不出口，就**不要列进 required_facts**。
  **背景档**（2026-11-15 §10.6 两档判据，可选）：**不承担主线因果解释责任**的纯背景
  事实（人物过往履历、身世细节——观众不知道也不影响看懂本集因果），登记后可在计划里
  另立 `"background_facts": ["f02", ...]`（**已登记事实的编号**，按 required_facts
  顺序 f01/f02/…）声明为背景档：背景档事实表达不完整（partial）时**放行**，不再进
  修复轮耗额度。**主线因果事实（身份揭示、动作因果、结局走向）不许列入**——判据对
  它们照旧全量核验；声明了不在清单里的编号会被拒收。不声明就全部按主线档（缺省从严）。
  注意：背景档**不是逃避表达的借口**——能表达就表达，它只是承认「这条信息观众
  不知道也不影响看懂」的登记选择；说反了（contradicted）照样拒收。
  **第三种承载：图外旁白**（2026-09-30 复核第 6 轮裁决）——原文**叙述**里必须让观众知道、
   **画面又拍不出来**的内容（身份、年龄、来历、前情），可以由图外旁白讲出来：把它写成
  `narration_lines` 里的一条（**原文叙述的完整句子，逐字**），让某条节拍标 `载体：旁白k`，
  事实那条写 `｜承载：Bn/旁白k` 并在旁白条目的 `fact_refs` 里登记同一个序号（**两处必须
  互相登记**，只写一侧会被拒收）。`source` 是**出处**：必须能在原文里逐字找到，并且
  **包含**这条正文（正文就出自它）——代码会拿它跟原文核对，随手填一句原文当出处会被
  拒收；`fact_refs` 必须写**整数**序号（`2`，不是 `"2"`／`2.0`）。
  ⚠️ 上面 JSON 里 `<...>` 括起来的是**占位符**，照抄会被拒收（实测有模型把示例文字
  当成内容填进去）——`source` 必须换成原文里真实存在的那一句。
  旁白与画面**同时发生**，不需要为它额外加镜头；但它和台词一样**占用发声时长**，
  条数要与预算相称。**不得**把叙述句伪装成人物台词（那会被台词门拒收），
  也不得自造旁白——旁白必须逐字来自原文叙述。
  **旁白不是"什么都能装"的兜底**：年龄、字号、家世、功名这些仍要按故事需要**取舍**
  （该省就省），不能先把它们都转成旁白、再靠加时长容纳。
  **每条声音条目要有自己的承载节拍**（2026-10-04 第四次实跑根因）：一条节拍只能标
  **一个**载体，所以 k 条旁白至少要落在 **k 条不同**的节拍上（各标 `载体：旁白1`、
  `载体：旁白2`…），台词同理。把多条旁白/台词都挂在同一条节拍上会被拒收
  （结果是那几条**成片里没人念**）。需要 k 条声音条目，就准备 k 条承载节拍。
  **旁白要选「一镜说得完」的原文句**（同一次实跑的 ③④ 类）：整条估时不超过单镜上限；
  **不要把好几个分句用逗号串成一句长旁白**——句内只有逗号/顿号、没有句末标点的长句
  无法合法切分（会被 `budget_unrepresentable` 拒收，须重选），宁可少讲一条，也别硬选。
  **旁白按 20~35 字一条写**（约 5~9 秒；单条不超过 {{NARR_MAX_CHARS}} 字 / {{SHOT_CAP}} 秒），
  一条旁白只讲一个信息点，不要把一整段身世/前情塞进一条。
  **先算发声账再定条数**：对白＋旁白按 4 字/秒估时，**合计不得超过 {{DURATION_MAX}} 秒**
  （合法区间 {{DURATION_MIN}}-{{DURATION_MAX}} 秒；优先目标 {{TARGET_MIN}}-{{TARGET_MAX}} 秒，
  但**不在目标带不是失败**，不要为凑目标机械增删声音）——这是总下界，画面动作不占它。算下来装不下的内容，
  要么改由画面承载，要么**不列进 required_facts**；不要先把事实全登记上、再指望修订轮
  加声音解决——事实一旦登记就冻结，修订层改不掉，只会把整集挤爆。
  **先定表达方式，再登记事实**（2026-09-30 复核第 5 轮：实跑的计划反复把身份/年龄/来历
  登记成必保留事实，却没有任何画面或台词真的表达它，于是每次都在计划层被打回）——
  按这个顺序做，不要反过来：
    1) 先想清楚这条事实**这一集到底怎么让观众知道**：哪个镜头**拍到**了什么、
       或者哪句**人物台词**说出口。想不清楚就说明它拍不出来；
    2) 再把它写成一条节拍的**正文**（或选进 `dialogue_lines`），让那条节拍是真的在演它；
    3) **最后**才把它登记进 `required_facts` 并标承载——承载指向的就是第 2 步那条节拍/那句台词。
  反面形态（一律会被拒收）：几条事实**都**指向同一个建立镜（例如都写 `承载：B1/画面`，
  而 B1 的正文只是环境交代）；把「两人**同框/同场**」当成「两人是**什么关系**」的演出
  ——同框只证明同处一景，证明不了身份、年龄、经历这类具体事实。
- dialogue_lines: 本集**选用的逐字台词**，从原文**逐字摘出**（不改写、不润色、不自造）；
  只收**人物说出口的话**——判定标准是原文里由「某道／说／问／喝道」引出的**引号内**文字，
  **只抄引号内的正文**。原文里的**叙述句（旁白）不算台词**，内心独白（「心中暗道」）也不算，
  **不得把叙述文字改标成台词**充数（旁白由镜头自己的旁白承担，见下条）。
  ⚠️ **本集至少要留 1 条**真正的人物台词：把叙述句塞进 dialogue_lines 会被核验判
  `verify_voice_not_speech` 并迁到旁白，**迁完就没有台词了**，生成门会以
  「计划未选用任何逐字台词」拒收整份计划。只收真正要拍的句子，宁少勿滥——每一句都占用
  时长，而时长由代码逐句估算（自报秒数不参与判定）
- omittable: 本集**可省略的内容**（不拍也不影响主线的原文段落），供预算不够时重选
- 时长预算（**先算再选，v6.132**）：本集正片**合法 {{DURATION_MIN}}-{{DURATION_MAX}} 秒**、**规划目标 {{TARGET_MIN}}-{{TARGET_MAX}} 秒（优先，不是硬门）**。
  目标带是引导，不是硬门：装得下、节奏合理时，不要为了落在目标带内填充或压缩内容。
  对白是时长的最大一项，**必须给画面动作/反应/过场留出时间**——每场只留最关键的一两句，
  不要把整段对话都列进来。**选多了本集就装不下**：会被预算门打回重选（反馈会带上代码
  算出的秒数），白费一轮；更严重的是会把整集挤爆。
- causal_chain: 每个关键转折必须具备起因→行动→结果→悬念；**每条末尾用「（Bk）」
  标注它对应的节拍编号**（k 按 `shot_beats` 顺序、必须真实存在；一条因果对应多条
  节拍时写「（B2、B3）」）。下游按这个身份把过程/时间证据限定到该关系；确实没有
  对应节拍时写「（未落节拍）」，不得省略标注。
- character_motives: 说明角色为什么这样做，并附原文证据
- shot_beats: 覆盖每条 main_events，按原文顺序排列；每个节拍只承载一条主要信息，标出信息目的和证据；
  末尾必须标**载体**（v6.138 事件履约契约）：`载体：台词k` = 由 `dialogue_lines` 第 k 句承载
  （k 按 dialogue_lines 顺序编号）；`载体：画面` = 由画面动作承载、不占台词时长。
  第三条合法值是 `载体：旁白k`（由 `narration_lines` 第 k 条旁白讲出来）。
  一个节拍只能有一个载体；之后重选台词增删时，受影响节拍的载体必须同步更新。
  **格式硬约束（解析器逐字匹配）**：节拍条目里的承载段必须以**全角竖线 `｜`** 起头，
  逐字写成 `｜载体：画面`、`｜载体：台词k` 或 `｜载体：旁白k`——`｜` 是全角竖线
  （U+FF5C），`：` 是全角冒号（U+FF1A）。**不要**写成 `；载体：画面`（中文分号）、
  `|载体：画面`（半角竖线）、`｜载体:画面`（半角冒号）或 `载体：画面`（前面没有 `｜`）。
  解析器只按 `｜载体：` 逐字匹配；分隔符不对时，这条节拍会被当成**没有登记载体**，
  后面所有承载检查都会失败。正例：`节拍：黄昏水湾全景｜本镜信息目的：交代环境｜原文依据：“夕阳西下……”｜载体：画面`；
  反例：`节拍：黄昏水湾全景｜本镜信息目的：交代环境｜原文依据：“夕阳西下……”；载体：画面`。
  每条节拍**恰好一个** `｜载体：` 段，放在条目末尾。
  载体**必须写单值**：`载体：台词3`、`载体：旁白2`——**不许写区间**（`台词1-2`、
  `旁白1-5` 都是无效登记，会被判「载体非法」打回）。要表达"这条声音由连续几个镜头
  承载"，就写到**一条**节拍上（生成阶段会按句末展开成连续镜头），不要拆成多条。
  一条节拍**同时**要承载画面与台词时：{beat_edit_rule}
  **时间语义**（预算与顺序都按这一口径读）：`载体：台词k／旁白k` 的节拍与那段声音
  **同时发生**，不额外占画面时间，所以**拆声音节拍不会增加画面下界**；`载体：画面`
  的节拍才各自独占 `MIN_SHOT_DURATION` 秒画面时间。
  **画面与声音并行**：节拍标了「载体：台词k／旁白k」时，它的画面照样拍它自己的内容
  ——声音与画面**同时发生**，**不要**为了一句台词或一条旁白额外加镜头。
  **旁白跨镜连续播放**：一条旁白比一个镜头长时，让**承载它的那条节拍**在生成阶段
  展开成 2-4 个镜头（与台词同一个做法），按句末把这条旁白分句讲完，代码按
  「从承载它的那一镜起的**连续镜头片段**」核验，**不截句**。
  **切分点只能落在原文已有标点处**：原文句中没有标点就整条落在承载节拍上——
  不得在句中另造切点、不得增删任何字符（含标点）。
  **旁白条目的起点必须落在原文标点边界**（句首，或前一个原文标点之后）：
  不得从句子中间开始登记（如把「若非如此，前几日往泰州府去时……」从「前几日」
  开始登记）——跨句衔接的前半段要么一并登记、要么整句不选。
  **同镜多段声音**：同一镜里既有台词又有旁白时，该镜同时声明**两条**节拍
  （一条「载体：台词k」、一条「载体：旁白k」）——声音条目各由自己的节拍承载。
- time_budget: 只写大致的分配倾向（**不必**报精确秒数——时长由代码按 dialogue_lines 逐句估算，
  自报秒数不参与判定）；对白与**同时发生**的画面动作不要重复计时
- emotional_arc: 一句话概括情绪走向
- climax: 全章最震撼/冲突最强的事件
- end_hook: 本章结尾已有的悬念，必须有原文依据；不得为了另拍钩子视频虚构事件
- hook_spoken: 钩子里**必须由角色说出口**的台词（如「喃喃自语『…』」里的那句），
  **逐字**抄自原文；它必须是 dialogue_lines 的**整句子集**（只说开头几个字不算），
  并且每一句都要在 `hook_carrier` 里声明承载节拍——那条节拍自己要标「载体：台词k」。
  引文只是被**提到**（如「他口中的那句话暗示…」）、或钩子本身是画面/悬念叙述 → 空数组。
  这一条不再靠「像不像说话」去猜：写进这个字段的，就是**必须拍出来说出口**的
- key_scenes: 需要重点刻画的关键场景（动作/情感高潮）
"""
from step01_script_gen.prompts import render_prompt_template as _render_duration_template  # noqa: F401
OUTLINE_PROMPT = _render_duration_template(OUTLINE_PROMPT)
_OUTLINE_SYSTEM_PROMPT = "你是短视频编剧，擅长从小说章节提炼叙事大纲，供分镜参考。只输出纯JSON。"
#: 首版提示里"一条节拍同时要承载画面与事实时怎么办"这一句的**按轮次取值**。
#: 历史（复核之十二 P2 的实跑根因）：首版写"必须拆成两条"，而**修订轮**的 `shot_beats`
#: 由上一版**冻结**（条数与正文逐项比对）⇒ 照首版那句做每轮都被
#: `core_field_changed: shot_beats` 拒收（实测：章 2 连续 3 轮）。
#: **2026-10-18（A 窄版，用户裁决"允许同镜声画共存"）**：不再要求拆成两条——
#: 事实的画面承载与声音归属分别建模（事实侧 `承载：Bn/画面`、节拍侧 `载体：台词k/旁白k`），
#: 两者可以落在**同一节拍**；两个措辞都按此统一，且**不扩大**任何编辑权限。
_BEAT_EDIT_RULE = {
    "first_version": ("**不必为同一处内容拆成两条**——事实**画面承载**与**声音归属**可以落在"
                      "**同一节拍**：该节拍照常标 `载体：台词k`／`载体：旁白k`，事实那条写"
                      "`｜承载：Bn/画面` 即可；**画面正文仍须表达所绑定的事实**。"
                      "一条节拍只能标**一个**声音载体（k 条台词/旁白至少要落在 k 条不同节拍上）。"),
    "revision": ("**本轮不许增删/拆分/合并节拍**——事实画面承载与声音归属**可以落在同一节拍**，"
                 "只需**保留有效声音引用**；只能把内容挂到**已有**节拍上（改末尾的"
                 "「｜载体：…」登记）；确实只有改节拍才能成立时，本轮无法完成，如实回报。"),
}
#: 这一轮**回什么**（`_replan_route` 的**唯一裁决**的取值，也是证据里 `route` 的取值）：
#: `"ops"` = 只回操作（`REPLAN_OPS_SCHEMA`，代码在旧计划上应用）；`"full_plan"` = 回
#: **一整份新计划**（`OUTLINE_SCHEMA` + 逐字基线 + 核心内容守卫）。schema、反馈块、
#: 应用器**都消费这一个值**（复核之十二 P1）。
ROUTE_OPS = "ops"
ROUTE_FULL_PLAN = "full_plan"
#: **`plan_revision.v2` 完整可编辑视图替换**（R1/R2）：模型回一整份视图、代码派生编号
#: 与承载关系。它取代新请求里的 ops / 受限 full_plan 二选一；那两个协议保留为
#: **冻结响应回放/兼容适配器**（不猜形状、不作隐藏失败重试）。
#:
#: 2026-10-11 起它也是 **hybrid 链路的生产形态**（`_replan_route`：mode 决定 v2 的形态）。
ROUTE_VIEW = "view"
#: **`plan_revision.delta.v1` 按 UID 的增量修订**（B 包）：**legacy 链路的生产形态**。
#: 模型只回**改动**（按稳定 id 增减改条目、显式删除、完整顺序、绑定与出处），冻结主张 /
#: 事件 / `plan_basis` 由本地基线保留、**不要求重抄**。
#:
#: ⚠️ 2026-10-11 隔离对照实验后，**hybrid 不再走它**（改 `ROUTE_VIEW`，见 `_replan_route`）：
#: 同一模型对增量协议 5/5 违约、对完整视图 0 拒收。它仍保留完整实现（legacy 在用，
#: 且历史 delta 归档仍按原协议回放）。协议按这个常量选，**不按响应形状猜**
#: （复核 2026-10-06 第八轮）。
ROUTE_VIEW_DELTA = "view_delta"
#: 强制重跑这一轮重选的开关（用户 2026-09-25：不自动重试，但要有**明确的重新规划入口**）.
#: 置 1 = 忽略计划里已记录的重选结论，重新跑一轮；默认空 = 沿用已记录的结论。
FORCE_REPLAN_ENV = "STEP01_FORCE_REPLAN"
_PLAN_BUDGET_FEEDBACK = """
# ★ 重选本集台词（预算反馈；本轮**只改台词**）

代码按**逐句时长估算器**核算了你上一版计划选用的台词（**不采信自报秒数**）：
- 已过原文逐字核验的台词：{lines} 句，估时 **{dialogue_sec:.2f} 秒**
- 已过原文逐字核验的**图外旁白**：{narr_lines} 条，估时 **{narration_sec:.2f} 秒**
- 本集正片**合法 {bmin:g}-{bmax:g} 秒**，**规划目标 {tmin:g}-{tmax:g} 秒**（画面动作、反应、
  过场都要占时间）
- 节拍 {beats} 个（画面/台词/旁白各有归属）——**节拍不是时间下界**：生成契约里
  「镜数由时长预算决定，不由节拍数决定」，节拍多不等于装不下、节拍少也不等于装得下；
  **唯一**能算时间的是上面那条发声估时

⇒ **发声内容（对白 + 旁白）**一项就 {dialogue_sec:.2f} 秒，**本集按当前选材装不下**。
请重新取材（复核第 7 轮：对白与旁白**共用同一份发声时长预算**，砍不掉旁白就装不下）：

1. **只从原文逐字摘**真正必须拍的对白——不改写、不润色、不自造、不拿旁白当台词；
2. 按**规划目标**把发声估时压到 **{tmax:g} 秒以内**：
   - 对白可以少选，每场只留最关键的一两句；
   - **旁白也可以少讲、甚至不讲**——旁白不是"什么都能装"的兜底，年龄、字号、家世、
     功名这些仍按**故事需要取舍**（该省就省），不能靠加时长容纳。
     删旁白要给 `narration_lines` 的**整表**（少给 = 只留这些）；被删旁白原先承载的
     事实**必须改由画面/台词承载**——`required_facts` 一条都不许删（删了会被拒收，
     这是本轮的核心内容守卫）；节拍上的
     「载体：旁白k」与事实上的「承载：B…/旁白k」必须同步改掉（编号会整体前移）；
3. **其余字段必须与上一版完全一致**（{protected}）：
   必保留事实一句都不能删，事件顺序不许改——**改了就会被拒收，这一轮白费**；
   （本行清单与代码里的守卫**同一份来源**：它列出的字段，守卫就逐项比对。
   {baseline_note}）
   唯一例外是**承载登记**（它是登记信息，不是事实本体，换台词就必须跟着改）：
   ① `shot_beats` 的「｜载体：…」标注（被删台词承载的节拍改标保留台词或「载体：画面」；
   节拍本体不许动）；② `required_facts` 每条末尾的「｜承载：B{{节拍号}}/台词k 或 画面」
   （**事实本体与它的「原文证据」一字不许改**）；③ 顶层 `hook_spoken` 与 `hook_carrier`
   （钩子那句必须整句留在 dialogue_lines 里；确实不再要求它说出口时，`hook_spoken` 给空数组、
   `hook_carrier` 给空串）；
4. {plan_fields_note}
"""
#: **与接口绑定**的措辞（复核之十二 P1）：同一份模板，按**本轮裁决的接口**渲染——
#: "这一轮能改什么 / 请求里那份计划该怎么用"必须与 schema / 应用器**一致**，否则模型
#: 照办也会被守卫拒收（`ops` 轮由代码在旧计划上打补丁：改节拍正文要带逐字原文依据，
#: 旧计划是**只读上下文**；`full_plan` 轮必须整份回、**节拍正文与原文依据一字不许改**
#: ——核心守卫比对的就是它，旧计划是**逐字基线**）。
_INTERFACE_ADVICE = {
    ROUTE_OPS: {
        "reorder_rule": "把该节拍拆成「画面动作镜」+「由**别人**在原文里"
                        "指向同一事实的完整短句承载」，两个动作的顺序必须与原文一致；",
        "beat_edit_rule": '**本轮允许改动 `shot_beats` 的正文与载体**（这是唯一例外）：'
                          '但每条节拍必须带「原文依据："…"」，引文要**逐字复制原文**'
                          '（至少连续 8 字逐字命中，少抄字会核不过）；',
        "carrier_escape": "用 `beat_ops` 把该节拍改成画面承载、该事实由别的合法短句承载",
        "baseline_note": "请求末尾附了**当前计划全文**（只读上下文——这一轮只回操作，"
                         "不要把它整份重写回来）。",
        # 复核之十二 P1：**做不到时的表达方式**也必须按接口说——操作协议里没有
        # `time_budget` 这个键，旧文案让模型去写标记，照做就被判「未知操作键」
        # （真实修订入口抓到过：`replan_ops` + "请在 `time_budget` 里写明…"）。
        "cannot_do": "若确实没有任何合法修法，就**回空操作**（`dialogue_ops`/`beat_ops` "
                     "给空数组、`fact_carriers` 给空数组；`hook_carrier`/`hook_spoken`/"
                     "`narration_lines` **整个键省略** = 不改）——这一轮会如实记成 "
                     "`no_change`（规划层认为没有可改之处），代码据此停下并把原因交还用户。"
                     "**不要**去写 `time_budget` / `omittable` 这类操作协议**碰不到**的字段"
                     "（会被判「未知操作键」，整轮白费）。",
        # 扫描用例抓到的第二处：`omittable` 同样**不在**操作协议里（可改字段只有
        # `dialogue_lines`/`shot_beats`/`required_facts`/`hook_carrier`/`hook_spoken`/
        # `narration_lines` 六项）——旧稿让模型"顺带更新 `omittable`"，照做同样是未知操作键
        "plan_fields_note": "`omittable` / `time_budget` / `plan_contract_version` 这类"
                            "字段操作协议**碰不到**，本轮不要写它们（要改选材就改 "
                            "`dialogue_lines` / `narration_lines`）。",
    },
    ROUTE_FULL_PLAN: {
        "reorder_rule": "把承载该节拍的「｜载体：…」改标成新选的那句台词或「画面」"
                        "（`shot_beats` 的**正文、顺序与条数一律不许改**）；",
        "beat_edit_rule": '**本轮 `shot_beats` 的正文与「原文依据」一字不许改**'
                          '（改了会被核心守卫拒收）——只许改末尾的「｜载体：…」登记段；',
        "carrier_escape": "把承载该节拍的「｜载体：…」改成「画面」、该事实由别的合法短句承载"
                          "（`shot_beats` 的正文不许动）",
        "baseline_note": "请求末尾附了**逐字基线**，照抄即可。",
        "cannot_do": "若原文确实没有能承载这些事实的合法台词与节拍，请在 `time_budget` 里"
                     "**明确写明**「台词不可表示：无合适替代」——代码会据此显式停止，"
                     "把内容取舍交还用户，而不是硬拆。",
        "plan_fields_note": "顺带更新 `omittable`（可省略内容）与 `time_budget`"
                            "（倾向性文字，不必报精确秒数）。",
    },
    # **`plan_revision.v2` 完整视图替换**（R1/R2）。旧两个协议保留为**冻结响应回放/
    # 兼容适配器**；新请求**一律**走 v2（工作包 1 第 3 条：旧 ops/full 不再是新请求的
    # 选项，只是回放入口）。
    #
    # ⚠️ 这一项**必须存在**（复核 2026-10-05 P1）：`_budget_feedback_block` 按
    # `_INTERFACE_ADVICE[_route]` 取文案，而预算分支**先于**接口分派执行——于是
    # 一个纯预算问题的 hybrid 计划，`_route` 已是 `ROUTE_VIEW`，却先走进预算分支去查
    # 这张表 ⇒ `KeyError: 'view'`。这不是"缺一条文案"，是**预算问题绕过了接口分派**；
    # 两处都要改（见 `revise_plan_once` 的 `_budget_ctx and _route == ROUTE_VIEW`）。
    ROUTE_VIEW_DELTA: {
        "reorder_rule": "改**关系**：每条事实由谁承载（`fact_bindings`）、每条节拍由谁发声"
                        "（`voice_ref`）、卡片挂在哪、事件归属——派生编号由代码算；",
        "beat_edit_rule": "**节拍正文、条数、载体都可以改**；节拍的「原文依据」仍须"
                          "**逐字复制原文**；改集合（增/删）时**必须**给出最终的完整 id 顺序；",
        "carrier_escape": "把该事实的 `carriers` 改指向另一个载体（另一条台词/旁白，"
                          "或新模式下的画面/文字卡），并让被删掉的载体解绑",
        "baseline_note": "请求里带了**当前可编辑视图本体**，你只回**改动**（增量）；"
                         "两个基线摘要原样回带。",
        "cannot_do": "若确实没有要改的地方，**什么都不给**（或所有改动块都空）——"
                     "代码会记 `no_change`（同样不采纳）。",
        "plan_fields_note": "`plan_basis` 里的 `climax` / `causal_chain` / `time_budget` / "
                            "`characters` 等字段由本地基线保留，**不用回抄、也不许改**；",
    },
    ROUTE_VIEW: {
        "reorder_rule": "改**关系**：每条事实由谁承载（`fact_bindings`）、每条节拍由谁发声"
                        "（`voice_ref`）、卡片挂在哪、事件归属——派生编号由代码算；",
        "beat_edit_rule": "**节拍正文、条数、载体都可以改**（v2 不锁 `shot_beats`）；"
                          "节拍的「原文依据」仍须**逐字复制原文**；",
        "carrier_escape": "把该事实的 `carriers` 改指向另一个载体（另一条台词/旁白，"
                          "或新模式下的画面/文字卡），并让被删掉的载体解绑",
        "baseline_note": "请求里带了**当前可编辑视图本体**，你要改的就是这一份；"
                         "两个基线摘要原样回带。",
        "cannot_do": "若确实没有任何合法修法，**原样回带同一份视图**——代码会比摘要，"
                     "一字不差会记成 `no_change`（同样不采纳）。**不要**自报通过、"
                     "不要放宽预算、不要输出 `passed`/`executable` 之类结论字段。",
        "plan_fields_note": "`frozen_facts[].claim`（正文主张）与 `frozen_events`（事件集合"
                            "与顺序）冻结；已有实体的 uid 必须保留；"
                            "`plan_basis` 里的 `climax`/`causal_chain`/`time_budget` 等"
                            "**关系之外**的字段也不许改。",
    },
}
_PLAN_REPRESENTABILITY_FEEDBACK = """
# ★ 重选本集台词 / 载体（单镜可表示性反馈）

以下 {n} 句选用台词**无法装进单镜 {cap:.0f} 秒**，且句内没有可用的**句末边界**
（。！？…；）切成 ≤4 段、每段 ≤ 上限——单镜装不下、按其他标点拆开会把一句台词
拆成句中碎片，下游硬门一律拒收（判据与拆分器/台词完整性门同源）：

{lines_block}

**已验算的可表示替代**（句末收尾、逐字来自原文，按保留信息量降序）：

{replacements_block}

请**按原文顺序重新规划受影响的节拍与载体**，硬边界如下：

1. **只从原文逐字摘**，不改写、不润色、不自造；
2. **有列出替代的，从列出的替代里选**（都已过单镜可表示性验算），不要另抽一句；
3. **不许用逗号截断的半句**——以「，」「、」收尾的片段虽然单镜装得下，成片里听起来
   是没说完的半句，不作替代；
4. 某句**没列替代**（它的出处通篇没有句末标点）时：**不得把某人的台词改派给另一个角色**，
   而要**按原文先后顺序重排载体**——{reorder_rule}
5. {beat_edit_rule}
   **必保留事实**（`required_facts`）每条的「原文证据："…"」同样要逐字可核。
   **没有原文证据的节拍/必保留事实一律拒收**；
6. `main_events` 不得删除，**事件顺序**不得调换；
7. {cannot_do}
"""
_PLAN_CARRIER_FEEDBACK = """
# ★ 更新节拍载体标注（载体反馈；本轮**只改台词与节拍的载体标注**）

以下 {n} 个节拍的载体标注指向的台词**不在当前选用台词里**（v6.138 事件履约契约）：

{lines_block}

节拍没有承载，成片就拍不出这件事（审计 MISSING_PLOT/MISSING_ACTION 的直接来源）。
请修复：

1. 把承载该节拍的**原文**台词重新选回 `dialogue_lines`（逐字，不改写）；
2. 或把该节拍的载体标注改为仍保留的台词（`载体：台词k`，k 按选用台词顺序编号）；
3. 或改标 `载体：画面`（由画面动作承载，不占台词时长）；
4. **节拍内容与顺序不得改动**——只许改「｜载体：…」标注，改了节拍本体整轮白费；
5. {cannot_do}
"""
#: 规划层在 `time_budget` 写了「无合适替代」时给模型的反馈（复核之十一：此前**没有**这块，
#: 于是这类计划收到的整份重写要求既没有原因、也没有旧计划）。判据由生产者记录触发
#: （`evaluate_plan` 的 `budget_no_alternative`），本块只解释**合法出路**。
#:
#: 复核之十二 P1：本块原来写着「`required_facts` 可以少条目，连同节拍一并取舍掉」——
#: 而核心守卫（`_plan_core_preserved`）要求事实本体与节拍正文、条数**逐项不变**。
#: **建议与守卫矛盾**的后果是实打实的：模型照反馈减少一条事实，随后被判
#: `core_field_changed: required_facts`（本轮实测复现）。已定裁决是**修反馈、保持守卫**：
#: 内容取舍只到"选哪几句台词"为止，必保留事实是用户给的硬边界。
_PLAN_NO_ALTERNATIVE_FEEDBACK = """
# ★ 规划层自己报告：不可表示的台词**无合适替代**（`time_budget` 标记）

代码**不代决内容取舍**。这一轮请给出**一整份新计划**，走其中一条：

1. **换承载方式**：把该事实改由**画面**承载（承载它的那条节拍的正文必须真的演出这条
   事实），或换成另一句**能在一镜里讲完**的原文台词（逐字原文、以句末标点收尾）；
   并同步改掉节拍末尾的「｜载体：…」与事实末尾的「｜承载：…」登记
   ——节拍**正文与原文依据一字不许改**，只许改末尾那一段登记；
2. **把装不下的那句从选材里去掉**（`dialogue_lines` 可以少条目）：但该事实**必须改由
   画面或别的合法短句承载**——`required_facts` 一条都不许删，`main_events` 与事件顺序
   也不许改（改了会被拒收，这一轮白费）。

**只把 `time_budget` 里那句标记删掉不算修好**：验收看的是内容取舍与承载关系，
不是那句标记。原文里确实找不到任何一种合法承载时，**保留这条标记**是**合法终局**——
生成前的门会据此显式停止，把内容取舍（删情节/换场次/拆集）交还用户。
"""
#: 规划层在 `time_budget` 写了「载体缺失：无合适承载」时给模型的反馈（同上）。
_PLAN_NO_CARRIER_FEEDBACK = """
# ★ 规划层自己报告：节拍**载体缺失、无合适承载**（`time_budget` 标记）

代码**不代决内容取舍**。两条合法出路：

1. **给出合法承载**：把这些节拍改标为仍保留的台词（`载体：台词k`）或 `载体：画面`
   ——**节拍正文与原文依据一字不许改**，只许改末尾的「｜载体：…」段；
2. **实在找不到承载**：保留这条标记——生成前的门会据此显式停止，把内容取舍交还用户
   （这是**合法终局**，不是失败）。

**只删标记不改内容不算修好**（验收看的是承载关系，不是那句标记）。
"""
#: **修法能力盘点表**（单一来源）：`问题 code → (动作, 修法落点字段)`。
#:
#: 动作有三种，决定这一轮走哪个接口：
#:
#: - `"ops"`        —— 操作协议能表达：替换/拆分/追加已有编号，或改声明键
#:                     （`dialogue_ops` / `beat_ops` / `fact_carriers` / `hook_carrier` /
#:                     `hook_spoken` / `narration_lines`）；
#: - `"content"`    —— 必须**新增/删除内容条目**（操作协议只能替换已有编号）⇒ 完整计划修订；
#: - `"plan_field"` —— 必须改操作协议**碰不到**的计划字段（例如 `time_budget`）⇒ 完整计划修订。
#:
#: 另有第四种 `"view"`：**`plan_revision.v2` 完整可编辑视图替换**能表达——关系层的任何
#: 改动（新增/删除/重绑载体、拆分节拍、卡片增删、声明事件归属、只更正出处）。v2 把
#: 承载关系收成**一份**（`fact_bindings`），模型只改视图，编号与登记由**代码派生**，
#: 所以"这个修法表达不了吗"在 v2 下几乎不再是问题——R §2.1 那类"操作按修改前编号、
#: 声明按修改后编号"的错位在 v2 下结构上不可能发生。
#:
#: 复核之十一 P1：分流**只看这张表**——"没有 `reselect_dialogue` 标记"这种**否定式**推断
#: 已被实测证伪：一条只在 `time_budget` 带「载体缺失：无合适承载」的合法计划被判
#: `expressible=True`、送进操作式接口，而该接口**拒收** `time_budget`（未知操作键），
#: 同一修正走完整计划接口反而守得住核心内容、验收归零。
#:
#: **表外/未登记 = 不可修**（fail-closed，记进 `undeclared` 并走完整计划修订）——
#: 记录级 `fix` 标记（`_FIX_MARK_TO_CAPABILITY`）是生产者对**这一例**的覆盖声明。
#: 生产者新加 code 却忘了登记时，行为是**安全**的（走能力更强的接口），且
#: `test_plan_phase_k_baseline_and_capability.py` 扫源码逐个核对本表与豁免表，
#: 表不会随新增记录悄悄腐烂。
#:
#: 落点字段是 `str`，或在**同一条 code 覆盖两个轴**时是 `tuple`（例如
#: `budget_unrepresentable` 的对白/旁白两侧）——两种形态的每一个落点都必须在操作
#: 协议能力范围内（同一份用例逐项核）。
PLAN_FIX_CAPABILITY = {
    # ---- 结构：整份计划要重建（结构门在验收链最前面短路，不会进操作应用器）----
    "structure_plan_missing": ("plan_field", "plan"),
    "structure_empty": ("plan_field", "plan"),
    "structure_events_type": ("plan_field", "main_events"),
    "structure_events_item_type": ("plan_field", "main_events"),
    # 空白事件**在有事件序号引用时**是结构错（`beat_events` 按序号引用事件）：
    # 修法是补齐那一条正文并重给完整计划——`plan_field` 那一档。
    "structure_events_item_empty": ("plan_field", "main_events"),
    "structure_events_count": ("plan_field", "main_events"),
    "structure_missing_climax": ("plan_field", "climax"),
    "structure_field_type": ("plan_field", "path 指定的字段"),
    "structure_field_empty": ("plan_field", "path 指定的字段"),
    "structure_positional_item": ("plan_field", "path 指定的编号字段"),
    "structure_beats_cover_events": ("plan_field", "shot_beats"),
    # 旁白表整个是声明键（`narration_lines`）——条目形态非法可以用整表声明修好
    "structure_narration_type": ("ops", "narration_lines"),
    "structure_narration_item": ("ops", "narration_lines"),
    "structure_hook_spoken_type": ("ops", "hook_spoken"),
    # 背景事实表（`background_facts`）的结构错：声明键整表重给（整份计划重写可表达）
    "structure_background_facts_type": ("plan_field", "background_facts"),
    "structure_background_facts_duplicate": ("plan_field", "background_facts"),
    "structure_background_facts_unknown_uid": ("plan_field", "background_facts"),
    # ---- 验收链本身的停止分支：判不了 / 根本没法核 ----
    "acceptance_incomplete": ("plan_field", "plan"),
    "plan_missing": ("plan_field", "plan"),
    "plan_fields_missing": ("plan_field", "plan"),
    "source_text_missing": ("plan_field", "plan"),
    # ---- 原文逐字核验：换掉那一句 / 那一条（操作协议能表达）----
    "source_not_in_novel": ("ops", "dialogue_lines"),
    "source_narration_not_in_novel": ("ops", "narration_lines"),
    "source_narration_not_in_source": ("ops", "narration_lines"),
    "dialogue_line_not_in_novel": ("ops", "dialogue_lines"),
    # ---- 内容取舍：只有增删条目能解 ----
    "plan_no_dialogue_lines": ("content", "dialogue_lines"),
    # 计划级：声明的验收版本无法识别（版本刷由**入口自己盖**，
    # 模型改不了这个字段）⇒ 操作协议表达不了，走整份重写。
    "planning_acceptance_version_invalid": ("content", "planning_acceptance_version"),
    # 总量超限的修法是**取舍发声条目**：对白只能整条换（操作协议表达不了增减），
    # 旁白是**整表声明**、可以少给——两轴都认（只写对白轴会在旁白侧漏判）
    "budget_infeasible": ("content", ("dialogue_lines", "narration_lines")),
    "budget_no_alternative": ("content", ("dialogue_lines", "narration_lines")),
    "carrier_hook_line_missing": ("content", "dialogue_lines"),
    # `carrier_fact_line_missing` 表内取"已有台词、补承载登记"；一句都没有时由记录级
    # 标记覆盖成"必须补选内容"（生产者按当时的台词表判，见 `plan_contract_records`）
    "carrier_fact_line_missing": ("ops", "required_facts"),
    # ---- 操作协议碰不到的计划字段 ----
    "carrier_missing_annotation": ("plan_field", "time_budget"),
    # 记录自带**轴**（`kind` = dialogue / narration）：对白侧换一句能在一镜里讲完的
    # 原文台词，旁白侧给 `narration_lines` 整表——两个落点都在操作协议能力内
    "budget_unrepresentable": ("ops", ("dialogue_lines", "narration_lines")),
    # ---- 承载/登记关系：改声明或改节拍载体标注就能修 ----
    "carrier_duplicate": ("ops", "shot_beats"),
    "carrier_unlabeled": ("ops", "shot_beats"),
    "carrier_beat_label_invalid": ("ops", "shot_beats"),
    "carrier_dangling": ("ops", "shot_beats"),
    "orphan_uncarried": ("ops", "shot_beats"),
    "carrier_fact_missing": ("ops", "required_facts"),
    "carrier_fact_decl_invalid": ("ops", "required_facts"),
    "carrier_fact_beat_missing": ("ops", "required_facts"),
    "carrier_fact_line_mismatch": ("ops", "required_facts"),
    "carrier_fact_line_unrelated": ("ops", "required_facts"),
    "carrier_fact_narration_missing": ("ops", "required_facts"),
    "carrier_fact_narration_mismatch": ("ops", "required_facts"),
    # 复核 2026-10-04 第四轮 P1：旁白正文**没有表达**这条事实。修法两轴都在操作
    # 协议能力内——改声明（`fact_carriers` 换承载）或换旁白正文（`narration_lines`
    # 整表），与 `budget_unrepresentable` 同形，故两轴都认（只写一轴会在另一侧漏判）。
    "carrier_fact_narration_unrelated": ("ops", ("required_facts", "narration_lines")),
    # 路线 3（用户 2026-10-04）：**逐字类载体**（台词/旁白）的正文必须表达事实的
    # **全部原文证据**——只表达一半时新增的两个 code。修法都在操作协议能力内：改声明
    # （`fact_carriers`）或换载体正文（台词整条换 `dialogue_ops`；旁白整表 `narration_lines`）。
    # 画面是**转述**载体，不做逐分句覆盖（合法形态就是"用画面演出"），故无对应 code。
    "carrier_fact_line_incomplete": ("ops", ("required_facts", "dialogue_lines")),
    "carrier_fact_narration_incomplete": ("ops", ("required_facts", "narration_lines")),
    "carrier_fact_visual_mismatch": ("ops", "required_facts"),
    "carrier_fact_visual_unrelated": ("ops", "required_facts"),
    "carrier_narration_field": ("ops", "narration_lines"),
    "carrier_narration_item": ("ops", "narration_lines"),
    "carrier_narration_fact_refs": ("ops", "narration_lines"),
    "carrier_narration_fact_missing": ("ops", "narration_lines"),
    "carrier_narration_fact_mismatch": ("ops", "narration_lines"),
    "carrier_narration_fact_unregistered": ("ops", "narration_lines"),
    "carrier_narration_source_missing": ("ops", "narration_lines"),
    "carrier_hook_spoken_missing": ("ops", "hook_spoken"),
    "carrier_hook_spoken_type": ("ops", "hook_spoken"),
    "carrier_hook_spoken_item": ("ops", "hook_spoken"),
    "carrier_hook_decl_invalid": ("ops", "hook_carrier"),
    "carrier_hook_decl_duplicate": ("ops", "hook_carrier"),
    "carrier_hook_beat_missing": ("ops", "hook_carrier"),
    "carrier_hook_narration_not_spoken": ("ops", "hook_carrier"),
    "carrier_hook_extra_decl": ("ops", "hook_carrier"),
    "carrier_hook_carrier_mismatch": ("ops", "shot_beats"),
    "carrier_hook_unlabeled": ("ops", "shot_beats"),
    # ---- 版本 6（`screen_hybrid`）呈现协议：全部走 `plan_revision.v2` 视图替换 ----
    # 理由（R1/R2）：这些 code 核的是**结构化关系**（`presentation.fact_bindings` /
    # `beat_uids` / `beat_events` / `screen_cards`）。旧 ops 协议只认 `｜承载：` 文案与
    # 数字编号，**表达不了**这些关系——按位置造一份数字声明只会把"结构化关系"降级回
    # 旧形状（也就是新模式要根治的那个漏口）。所以它们一律标 `view`：由 v2 请求回整份
    # 视图、代码派生编号与应用器做引用转换。**不标 `plan_field`**——那会让 `_replan_route`
    # 把它们送去 `revise_plan_full`，而完整计划轮的核心守卫锁着 `shot_beats` 条数与正文，
    # 恰恰改不了这些关系（复核之十二的教训：能做什么操作由**接口层**说，不由文案说）。
    "presentation_block_missing": ("view", "presentation"),
    "presentation_schema_unknown": ("view", "presentation.schema"),
    "presentation_mode_invalid": ("view", "presentation.mode"),
    "presentation_narration_forbidden": ("view", "narration_lines"),
    "presentation_unreadable": ("view", "presentation"),
    "presentation_relation_invalid": ("view", "presentation"),
    "presentation_beat_uids_mismatch": ("view", "presentation.beat_uids"),
    "presentation_beat_uids_duplicate": ("view", "presentation.beat_uids"),
    "presentation_carrier_dangling": ("view", "presentation.fact_bindings"),
    "presentation_carrier_kind_invalid": ("view", "presentation.fact_bindings"),
    "presentation_visual_body_missing": ("view", "shot_beats"),
    "presentation_beat_evidence_missing": ("view", "shot_beats"),
    "presentation_beat_evidence_not_in_novel": ("view", "shot_beats"),
    "presentation_card_text_empty": ("view", "presentation.screen_cards"),
    "presentation_card_not_in_novel": ("view", "presentation.screen_cards"),
    "presentation_voice_text_empty": ("view", "presentation.fact_bindings"),
    "presentation_voice_not_in_novel": ("view", "presentation.fact_bindings"),
    "presentation_voice_orphan": ("view", "presentation.fact_bindings"),
    "presentation_reading_budget_exceeded": ("content", "presentation.screen_cards"),
    "presentation_hook_spoken_dangling": ("view", "presentation.hook_bindings"),
    "presentation_hook_spoken_lost": ("view", "hook_spoken"),
    "presentation_card_beat_missing": ("view", "screen_cards"),
    "presentation_card_item_invalid": ("view", "screen_cards"),
    # 卡片**容器**不是数组 / 字段（`text` / `template` / `placement` / `anchor`）类型不对 /
    # 可选出处 `source_spans` 的容器或成员类型不对：修法都是"按 schema 给出正确类型"，
    # 视图层表达得了（`upsert.screen_cards`）。
    "presentation_cards_type": ("view", "screen_cards"),
    "presentation_card_field_type": ("view", "screen_cards"),
    "presentation_card_source_spans_type": ("view", "screen_cards"),
    "presentation_card_source_spans_item": ("view", "screen_cards"),
    # 卡片节拍的**类型**违约（`1.9` / `true` / 字符串）：修法同"节拍号不对"——换一个
    # 合法整数节拍号，视图层表达得了。
    "presentation_card_beat_type": ("view", "screen_cards"),
    # 事件归属表的形状/行/序号违约：修法是把 `beat_events` 写成与节拍等长的数组的数组、
    # 每项用 1..N 的整数序号——视图层（`upsert.beats[].event_uids`）表达得了。
    "presentation_beat_events_shape": ("view", "presentation.beat_events"),
    "presentation_beat_events_item": ("view", "presentation.beat_events"),
    "presentation_beat_events_index": ("view", "presentation.beat_events"),
    # 内容核验（R4）：**不是**视图能改的——它要的是"核验记录"，由独立核验给出。
    # 标 `content` 是为了让它走能力更强的接口并在反馈里显式说明；真正的修法在
    # `shared/content_verification.py`（补证据 / 换载体 / 缩窄主张由生产者决定）。
    "verify_record_missing": ("content", "plan_verification"),
    # 「原文是否支持主张」这一轴（工作包 2 第 2 条）。它与载体轴**分账**：
    # 载体轴的修法是换载体/补正文，本轴的修法是**补齐出处或由故事侧改主张**——
    # 两者都不是视图能表达的，所以都标 `content` 并在反馈里说清是哪一轴。
    "verify_source_support_missing": ("content", "plan_verification"),
    "verify_source_verdict_invalid": ("content", "plan_verification"),
    "fact_basis_invalid": ("content", "required_facts"),
    # 规划期问题（2026-11-10）：一条事实的「原文证据」用省略号跨过原文中间内容，
    # 逐字承载（台词/旁白）只能覆盖一半；而事实正文在修订期冻结，换载体解决不了。
    # 标 content = "必须改内容"，让它走完整计划路由并在反馈里说清：
    # 真正的修法是在**生成大纲时**把复合事实拆成两条（各引一段连续原文）。
    "fact_evidence_noncontiguous": ("content", "required_facts"),
    # 规划期**格式**问题（2026-11-10 R1）：节拍载体段写了 `；载体：` / `|载体：` /
    # `｜载体:` 等解析器不认的分隔符。只改末尾的载体登记段即可（ops），不改正文；
    # 与 `fact_evidence_noncontiguous` 一样是规划层问题，但修法不同：那条要拆事实，
    # 这条只要把分隔符改回全角 `｜载体：`。
    "carrier_format_invalid": ("ops", "shot_beats"),
    "source_preservation_failed": ("content", "required_facts"),
    "verify_source_revision_context": ("content", "plan_verification"),
    "verify_source_preservation_record": ("content", "plan_verification"),
    "verify_source_preservation_identity": ("content", "plan_verification"),
    "verify_source_preservation_evidence": ("content", "plan_verification"),
    # **载体支座**（观众从实际展示正文里能不能得到这条主张）：修法是**换/加载体**，
    # 而载体与绑定正是视图层能改的（`upsert.screen_cards` + `fact_bindings`）——
    # 所以标 `view`，不标 `content`（后者会让这条记录看起来"接口表达不了"）。
    "verify_plan_coherence": ("view", "shot_beats"),
    "view_binding_legacy_visual_mismatch": ("view", "presentation.fact_bindings"),
    "view_binding_dangling": ("view", "presentation.fact_bindings"),
    "view_binding_empty": ("view", "presentation.fact_bindings"),
    "view_voice_unit_unplaced": ("view", "shot_beats"),
    "verify_coherence_record": ("content", "plan_verification"),
    "verify_coherence_identity": ("content", "plan_verification"),
    "verify_coherence_evidence": ("content", "plan_verification"),
    "verify_fact_unsupported": ("view", "presentation.fact_bindings"),
    "verify_fact_unknown": ("view", "presentation.fact_bindings"),
    "verify_support_span_missing": ("view", "presentation.fact_bindings"),
    "verify_support_span_not_exhibited": ("view", "presentation.fact_bindings"),
    # 送进核验的视图自己没过准入：修法是**把关系修好**（视图能表达）。
    "verify_input_rejected": ("view", "presentation"),
    # 这三类是**运行级**状态：修法是"再取一份核验记录"，不是改计划——
    # 与 `verify_record_missing` 同一档（由独立核验给出，不由视图层表达）。
    "verify_call_failed": ("content", "plan_verification"),
    "verify_bad_response": ("content", "plan_verification"),
    "verify_deadline_exhausted": ("content", "plan_verification"),
}
#: **不进修订分流**的 code（源码扫描用豁免表，每条附理由）。
#: 它们要么是**候选层/镜层级**的记录（核的是成片镜头，不是计划），
#: 要么是**响应协议/运行级**的状态码——都不会作为计划验收问题进 `_fix_capability`。
_FIX_CAPABILITY_OUT_OF_SCOPE = {
    "beats_not_carried": "候选层：镜头没承载节拍（核 script 不是 plan）",
    "plan_refs_line_not_in_shot": "候选层：镜头的 plan_refs 声明越界",
    "plan_refs_missing": "候选层：镜头缺 plan_refs 声明",
    "plan_refs_narration_missing": "候选层：镜头缺旁白声明",
    "plan_refs_not_a_number": "候选层：plan_refs 编号非法",
    "plan_refs_out_of_range": "候选层：plan_refs 编号越界",
    "plan_refs_pairing_broken": "候选层：plan_refs 配对破损",
    "plan_refs_stale_plan": "候选层：plan_refs 指向的计划版本已过期",
    "illegal_response": "响应协议：拒收记录（不是计划验收问题）",
    "lightweight_plan_identity_invalid": "轻量计划身份块不成立：责任在轻量规划生产者；轻量计划不进修订分流（失败即停在计划层）",
    "canonical_beat_count_mismatch": "修订事务内部：新建声音后投影读回的身份配对失败（整轮拒收，不是计划验收问题）",
    "canonical_voice_kind_mismatch": "修订事务内部：新建声音后投影读回的身份配对失败（整轮拒收，不是计划验收问题）",
    "canonical_voice_identity_conflict": "修订事务内部：新建声音后投影读回的身份配对失败（整轮拒收，不是计划验收问题）",
    "response_not_json": "响应协议：正文不是 JSON",
    "outline_invalid": "首版尝试结果码（不是计划验收问题）",
    "deadline_exhausted": "运行级：规划截止耗尽",
    "structure_inconsistent": "生成前门的事务一致性码（不是计划验收问题）",
    "adaptation_gate_error": "适配门运行错误（不是计划验收问题）",
    "split_actions_not_exclusive": "拆分动作互斥校验（候选层结构问题）",
    "split_adoption_view_invalid": "拆分采纳视图非法（候选层结构问题）",
    "split_target_required": "拆分目标缺失（候选层结构问题）",
    "split_view_unreadable": "拆分视图不可读（候选层结构问题）",
    "verification_capacity_exhausted": "核验容量耗尽（运行级，不是计划验收问题）",
    "verification_unavailable": "核验不可用（运行级，不是计划验收问题）",
    "carrier_fact_label_mismatch": "S13 轻量多承载结构校验：责任在计划生产/分配事务，不进旧操作式修订分流",
    "carrier_narration_fact_ref_missing": "S13 多承载反向登记缺失：计划生产/分配事务责任，不进旧操作式修订分流",
}
#: 回放开关的"按旧能力表选路"取值（**旧路由器**，仅回放时可达）。
ROUTE_AUTO = "auto"
#: 旧协议**只**用于回放的显式标记（调用点必须写这个，不写就不许走旧路）
ROUTE_REPLAY_OPS = ROUTE_OPS
ROUTE_REPLAY_FULL_PLAN = ROUTE_FULL_PLAN
#: **正文与出处必须逐字来自原文**——两条 v2 修订协议**共用这一份**（在
#: `_replan_by_view` 里拼进请求正文）。
#:
#: 为什么必须写在请求里（2026-10-11 的**离线回放**诊断，见交付记录「完整视图三轮轨迹回放」）：
#: 统一验收链按 `presentation_card_not_in_novel` / `presentation_voice_not_in_novel` /
#: `presentation_beat_evidence_not_in_novel` **逐条核**"正文是不是原文片段"，而修订请求
#: 此前**一个字都没提**这条规则——只有**首版**提示（`HYBRID_PROMPT_BLOCK`）里有。
#: 实测（run4 第 3 轮）：模型为补齐 `verify_fact_unsupported[f06]`（反馈原文是
#: "未展示听香是杨旭花两百贯宝钞买来的美人"）新建了一张卡，正文**直接照抄了反馈里那句
#: 描述**——那句是判据在说"哪里不够"，不是原文；新增卡片于是被判
#: `presentation_card_not_in_novel`。那一轮输入只有 2 条问题，回来却变成 5 条。
#:
#: 这就是"**请求不许省略守卫会拒收的规则**"，与复核之十二那条"反馈不许承诺守卫禁止的
#: 事"是同一枚硬币的两面。规则文字与 `plan_feasibility.source_contains` 同源：
#: 归一化后按**子串**命中；省略号统一形式后仍参与比对。
#: 规则正文的模板：归一化那句**不留手写副本**，由 `{norm_note}` 从判据渲染
#: （见 `plan_feasibility.source_norm_note`）。
_SOURCE_VERBATIM_RULE_TEMPLATE = """
**正文与出处必须逐字来自原文**（本地判据逐条核，违反整份候选不予采纳）：
- 卡片 `screen_cards[].text`、对白 `dialogue_units[].text`、旁白 `narration_units[].text`、
  节拍的「原文依据」`beats[].evidence`——**必须能在原文里一字不差地找到**：
  不许改写、不许概括、不许自造。（{norm_note}）
- ⚠️ **不许把「本轮未通过的项目」里那句说明抄成正文**：那是判据在说"哪里不够"，
  **不是原文**，照抄它一定核不过。要新增或改写正文时，请**回到上面的原文**里找出
  能表达该主张的那一句（或那段连续文字），**原样**抄进 `text`。
- 要给某条事实补载体、而原文里找不到能表达它的句子时：**改挂到一条已有逐字正文的
  载体上**（或另选一段逐字原文），**不要自己造句**。
"""
def source_verbatim_rule() -> str:
    """**逐字规则的请求正文**（hybrid / legacy 两条 v2 修订协议共用这一份）.

    ⚠️ 归一化那句**每次现渲染**（`source_norm_note()`），不在模块加载时冻结——
    判据的标点集一变，发出去的提示随即跟着变，不存在"改了判据、提示还是老口径"的窗口。
    """
    return _SOURCE_VERBATIM_RULE_TEMPLATE.replace("{norm_note}", source_norm_note())
_PLAN_CARRIER_RELATION_FEEDBACK = """
# ★ 承载关系必须**双向闭合**（当前计划不满足，本轮只修这个）

- 同一个节拍写了**多个**「｜载体：…」段（承载关系不是唯一记录，代码只认第一段）：
  {dup}
- **没有任何节拍承载**的选中台词（生成契约里没人告诉模型这句放哪儿，成片会丢这句，
  候选层台词门随后整稿拒收）：{orphan}
- **没有任何节拍承载**的图外旁白（选中了旁白却没人讲，成片里没人念）：{orphan_narr}
- **没有载体标注**的节拍（计划带了标注就必须每条节拍恰有一个载体）：{unlabeled}

本集共 {n_lines} 句选用台词、{n_narr} 条图外旁白。请用 `beat_ops` 把承载关系补成闭合：
每句台词都有（且只有）一个节拍用「载体：台词k」声明承载它，每条旁白都有（且只有）
一个节拍用「载体：旁白k」声明承载它；每条节拍只留**一个**载体段。
**一条节拍要同时承载画面与台词时必须 `split`**（或 `insert_after` 另立一条）
——单条节拍只能有一个载体，用替换是改不出来的。
**改某条节拍的载体时，要同时把失去承载的那句指派到别的节拍上。**
"""
#: 操作式请求的**只读上下文**基底：只给原文，**不给**"输出整份大纲"的格式要求。
#: 2026-10-02 复核 P1：此前操作式请求把 `OUTLINE_PROMPT`（含「# 输出格式」整份 JSON
#: 字段表）当基底，与"只回操作"自相矛盾——模型会按"整份大纲"的要求把 schema 必填的
#: 声明键填成空值，静默清掉合法声明（`hook_carrier` 就是这么被清掉的）。
#: 两条操作式路径（`_replan_by_ops`、预算重选的操作分支）**共用**它。
_REVISION_NOVEL_PROMPT = """
阅读以下小说原文——**它只是上下文**，不要输出整份大纲。

# 小说原文
{novel_text}
"""
#: 新模式追加到规划提示的规则块（**只在新模式下拼接**，不改旧模式的提示面）。
HYBRID_PROMPT_BLOCK = """
# 本集为**画面文字卡模式**（`screen_hybrid`）
- 本集**不使用图外旁白**：`narration_lines` 必须给**空数组** `[]`。原文叙述里必须让观众
  知道、画面又拍不出来的内容，改用**文字卡**表达。
- 文字卡写在 `screen_cards` 里，每条：
  `{{"beat": B节拍号, "template": "character|time_place|background",
     "text": "**原文里逐字照抄的片段**"}}`
  `beat` 是**承载它的那条节拍**（那条节拍的正文要演出这段信息对应的动作，
  卡片只是把观众看不出来的东西写清楚）。
- `text` 必须是原文的**逐字片段**（能在原文里一字不差地找到），不许改写、不许概括、
  不许自造。卡片只是把原文写出来，不新增内容。
  （**修订轮**同一口径见 `source_verbatim_rule()`——那条同时覆盖卡片/对白/旁白/原文依据，
  且点名了"别把反馈里的描述抄成正文"这个实测踩过的坑；两处口径相同，改一处要同步另一处。）
- 三类模板：`character` 人物介绍（姓名/字/年龄/身份）、`time_place` 时空说明、
  `background` 背景信息。**模板标题是样式**，不用你写。
- 卡片**有阅读时间预算**：一条卡的字数越多，需要的展示时间越长；预算不够会被拒收
  （须选完整且更短的逐字片段，或把可演的信息转移给画面/合法对白；不删核心事实）。
  分页不会降低总阅读时间，多张卡还各有静置成本。**不要**把整段原文都搬进卡片。
- 人物对白照旧：`dialogue_lines` 与「载体：台词k」的规则不变。
- **事件归属要显式写**：`beat_events` 与 `shot_beats` **等长**，第 i 项写第 i 条节拍承接的
  `main_events` 序号（1 起，可以是多个）。每个主要事件至少被一条节拍承接，事件先后不得
  回退。**代码不会替你按顺序猜**——不写就会被判「事件归属未声明」。
- 卡片挂在画面节拍上时，这条事实就是**画面与卡片联合承载**：画面演出动作，卡片把镜头里
  看不出的姓名/时间/身份写清楚。两边合起来才算完整表达。
- **卡片承载的事实这样声明**：`｜承载：B节拍号/卡片k`——`k` 是 `screen_cards` 里的
  **第 k 条**（1 起，全局序号），节拍号写**这张卡挂在哪条节拍上**。写 `文字卡k` 一样认。
  词表是 `{carrier_words}`；**写不出来、序号越界、卡片不在声明的节拍上，都会被拒收并
  原样回给你**（不替你猜、不按位置补、不静默清成「没有载体」）。
"""
