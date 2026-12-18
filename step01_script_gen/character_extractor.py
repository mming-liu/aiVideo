"""step01_script_gen.character_extractor - 角色提取模块

功能：
- extract_characters(): 从小说原文提取角色
- CHARACTER_EXTRACTION_PROMPT: 角色提取 prompt 模板
"""

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import json
import re
from shared.character_bank import CharacterBank
from _text_gen import create_service, TextGenerationRequest, config as text_config
from step01_script_gen.transient_states import strip_transient_states as _strip_transient_states


# ========================================================================
# 角色提取 prompt
# ========================================================================

CHARACTER_EXTRACTION_PROMPT = """
从以下小说原文中，提取所有出场人物。

已知角色库（若角色已在库中，请确认其出场，描述本章中的衣着变化，以及性别/年龄是否变化）：
{known_characters}

# 输出格式
只输出纯JSON，必要markdown代码块标记，不要任何前后缀文字。格式如下：
{{
  "characters": [
    {{
      "identifier": "人物名称（若该角色已在已知角色库中，必须严格沿用已知角色库中的 identifier，严禁用官职、尊称或「姓氏+官职/称谓」替换已有本名；例外：若前章临时代称在本章揭晓真名，则 identifier 改填新揭晓的真名、revealed_from 填前章临时代称，严禁两者填同一名称）",
      "gender": "male 或 female，表示性别",
      "age_range": "young(青年) / middle(中年) / old(老年)，表示大致年龄段",
      "static_features": "外貌、体型等不变特征（如：剑眉星目，黑发束冠，身姿挺拔）",
      "dynamic_features": "本章常服基线与常规发饰（如：玄色劲装，束发木簪）",
      "address_forms": [{{"term": "称呼", "by": "谁这么称呼（旁白/通用官职留空串）", "context": "关系或场景"}}],
      "revealed_from": "若该角色在前章使用临时代称而本章揭晓真名，填前章临时代称（此时 identifier 填新真名，严禁与 revealed_from 同名），否则空串",
      "is_visible": true,
      "is_new": true
    }}
  ]
}}

# 规则
- identifier 必须使用小说中的原名，跨章保持一致
- 同一个人物只出现一次
- gender: 根据外貌/声音/名字判断性别，male=男性，female=女性
- age_range: 根据外貌描述/身份判断年龄段，young=青年(20-35岁)，middle=中年(36-55岁)，old=老年(56岁以上)
- static_features 描述脸型、五官、发式、体型等不随场景变化的特征
- **严禁跨角色比较或借代**：static_features 与 dynamic_features 仅描述本角色自身客观可视化的五官、体型与衣着特征，严禁引用其他角色名字作比较或借代（禁止写「与某人一般无二 / 像某人 / 比某人结实」等）
- dynamic_features 只写**本章常服基线与常规发饰**；严禁写入单镜瞬态（赤足/赤着双脚/衣襟敞开/袒腹/披头散发/满脸血点/浑身湿透）、伤口、手持道具或动作——它是拼进全章每个镜头的角色前缀，写进去等于让每个镜头都长成这样
  瞬态与动作改由各镜 prompt / frame_layouts.*.states 局部表达（伤口、手持物、当前姿态都属于镜头层）
- 描述要具体可视化：不要用"英俊"，要写"剑眉星目、"
- **static_features 必须包含「脸型」描述，按角色气质选具体人类五官词（跨章锁脸防变脸）**
  ⚠️ 禁止任何「X系脸」动物比喻词（鹿系脸/猫系脸/狐系脸/天鹅脸/犬系脸）——会诱导图片模型画出兽耳兽脸。
  按气质选用人类五官组合：温婉女主→杏圆脸+大而清澈的杏眼+眼神温润；刺客/杀手→细长丹凤眼+眼尾微挑+眼神清冷警觉；
  妖妃/宠姬→眼尾微挑+尖下巴+眉眼妩媚；名门闺秀→修长鹅蛋脸+高鼻梁+清晰下颌线；山野配角→圆脸+自然肤色+质朴五官
  示例：'鹅蛋脸，大而清澈的杏眼，眼神温润，黑发挽髻，身姿袅娜'
- is_new: 该人物是否不在已知角色库中
- address_forms: 同一个人因场景或关系不同出现的官职、敬称、绰号、简称等异称，必须绑定 `by` 与 `context` 写入 `address_forms`，严禁另建重复角色。
- 同音异体写法归并：若原文对已知角色出现同音字、异体字或一字之差的写法，必须收入该角色的 address_forms，严禁另建或漏收。
- 已知角色复名与称谓归并：当本章原文用官职、尊称或「姓氏+称谓」指代已知角色库中的人物（同姓且身份/职位/情节吻合）时，必须复用库中既有 identifier、设 is_new: false，并将本章新出现的官职/尊称写入该角色的 address_forms（旁白/通用官职 by: ""，特定人物称呼填对应说话人 by）；纯人称代词（你/我/他/她等）不要写入 address_forms。
- **已故角色禁止合并与尸体复用**：已知角色库中标明「【已故】」的角色在前章已经死亡，严禁将本章新出场的活人（包括外貌极似者、替身或尚未报出真名者）合并到已故角色名下；新出场的活人必须作为独立新角色建档（is_new: true）。若已故角色在本章以尸体、灵位或回忆形式出现，仍须复用其既有 identifier（is_new: false），严禁另建新角色或改写其既有常服基线。
- **名与字/号及临时称谓揭晓**：同一人物在古文中以「名」与「字/号」（含以尸体形式出现时）互称时，必须归并到既有 identifier 并把字/号写入 address_forms，严禁另建 is_new: true 条目；仅对活人替身/新出场活人新建条目。若前章以临时代称建档的角色在本章揭晓真名，identifier 改填真名并填写 `revealed_from` 为前章临时代称（严禁两者填同一名称）。
- 提取所有核心角色、具名重要配角以及跨镜出场的关键反派/代称角色（供下游统一建肖像库），忽略纯粹无名背景路人/群演。**未具名角色严禁使用无区分度的裸泛指代称**（如「神秘人」「黑衣人」「刺客」「乞丐」「男子」「女子」等通用词），必须带原文身份、行为或场景限定词，避免跨章复用撞车。

# 小说原文
{novel_text}
"""


# 角色名结尾可剥除的标点/称谓残余（LLM 常把「杨旭。」「杨旭，」的句读带进 identifier）
_TRAILING_NOISE = "。，、；；：:！!？?、 　"

# 全角→半角映射（B2 修复：LLM 可能输出全角字母/数字，导致「李A」「李A」两个名字）
_FULLWIDTH_MAP = {
    ch: chr(ord(ch) - 0xFEE0) for ch in "ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
}


def _normalize_identifier(name: str) -> str:
    """角色名规范化（B2 修复 08-11）：strip + 剥尾部标点 + 全角字母归一.

    LLM 从原文摘取角色名时常把句读标点带进 identifier（「杨旭。」「杨旭，」），
    且可能用全角字母（「李Ａ」），导致同一角色被注册成两个独立角色
    （character_bank 按 identifier 精确 key 存）。这里归一化后再判重。
    """
    if not name:
        return name
    out = str(name).strip(_TRAILING_NOISE)
    for full, half in _FULLWIDTH_MAP.items():
        if full in out:
            out = out.replace(full, half)
    return out


# 相似名去重（B2 修复）：完全一致（归一化后）视为同一角色合并；
# 近似名（如「杨旭」vs「杨旭.」）在剥尾部标点后已一致，自然合并。
def _dedup_characters(chars: list[dict]) -> list[dict]:
    """按归一化后的 identifier 去重（B2 修复 08-11）.

    合并策略：保留首个出现条目，把重复条目的 static/dynamic_features 合并
    （两者互补时），避免「杨旭」「杨旭。」被注册成双角色后：
    - character_bank 出现两个 key（肖像/特征分裂）
    - prompt 锚点 [杨旭: ...] 只命中一个，另一个永远无肖像
    """
    seen: dict[str, dict] = {}
    order: list[str] = []
    for c in chars:
        ident = (c.get("identifier") or "").strip()
        norm = _normalize_identifier(ident)
        if not norm:
            continue
        c["identifier"] = norm
        # D5：dynamic_features 是**全章前缀**（拼进每个镜头 prompt 开头），
        # 只能写常服基线与常规发饰。单镜瞬态（赤足、衣襟敞开、浑身湿透…）
        # 在这里剥离，由各镜 prompt / frame_layouts.*.states 局部表达。
        if c.get("dynamic_features"):
            c["dynamic_features"] = _strip_transient_states(str(c["dynamic_features"]))
        if norm in seen:
            existing = seen[norm]
            # 合并 static/dynamic（已有则保留，新条目补充空字段）
            for field in ("static_features", "dynamic_features"):
                cur = existing.get(field, "")
                new = c.get(field, "")
                if new and new not in str(cur):
                    existing[field] = (str(cur) + "，" + new).strip("，")
            continue
        seen[norm] = c
        order.append(norm)
    # 保持原顺序返回
    return [seen[n] for n in order]


# ========================================================================
# 角色提取函数
# ========================================================================

def extract_characters(
    novel_text: str,
    bank: CharacterBank,
    *,
    prior_handoff: dict | None = None,
    deadline_monotonic: float | None = None,
) -> "list[dict] | None":
    """从小说原文提取角色， 已知角色只确认出场，新角色描述外貌.

    Returns:
        `list[dict]`：提取成功（**空数组 = 真的没有角色**）；
        `None`：**这次没产出**（调用失败 / 解析失败）——调用方据此**不写库**，
        也不许把"没跑成"记成"预提取到 0 个已保存"（2026-10-02 日志复核：
        鉴权失败那轮就是这么把 0 条写进库并报成功的）。
    """
    dead_chars: set[str] = set()
    if isinstance(prior_handoff, dict):
        for cname, cstate in (prior_handoff.get("characters") or {}).items():
            if isinstance(cstate, dict) and cstate.get("alive") is False and str(cname).strip():
                dead_chars.add(str(cname).strip())

    known_ids = bank.get_all_identifiers()
    known_text = "（暂无已知角色）"
    if known_ids:
        lines = []
        for ident in known_ids:
            char = bank.get_character(ident)
            if char:
                sf = str(char.get("static_features") or "").strip()
                df = str(char.get("dynamic_features") or "").strip()
                hint = CharacterBank.format_address_forms_hint(char.get("address_forms"))
                hint_tag = f"（{hint}）" if hint else ""
                desc = f"{sf}；常服：{df[:60]}" if df else sf
                dead_tag = "【已故】" if ident in dead_chars else ""
                lines.append(f"  - {ident}{hint_tag}{dead_tag}: {desc}")
        if lines:
            known_text = "\n".join(lines)

    prompt = CHARACTER_EXTRACTION_PROMPT.format(
        known_characters=known_text,
        novel_text=novel_text,
    )
    service = create_service()
    from _text_gen.deepseek_schema import CHARACTERS_SCHEMA
    req = TextGenerationRequest(
        system_prompt="你是小说人物分析专家，精确提取出场人物信息。只输出纯JSON，不要任何额外文字。",
        user_prompt=prompt,
        # v6.62.6（09-09）20000 → TEXT_EXTRACT_MAX_TOKENS（默认 6000）：给偶发重复
        # 退化封顶（09-08 实测本调用正常输出仅 596 tokens，同批 object_extractor
        # 退化时一路写到 20000 顶）。人物特别多的章节可在 .env.content 调高。
        # 不开 allow_truncated：下面是裸 json.loads + 花括号切片，没有 _truncate_fix
        # 那样的列表项抢救能力，放行截断只会换成一句更含糊的「JSON 解析失败」。
        max_tokens=text_config.TEXT_EXTRACT_MAX_TOKENS,
        temperature=0.3,
        json_schema=CHARACTERS_SCHEMA,
        deadline_monotonic=deadline_monotonic,
    )
    result = service.generate(req)
    if not result.success:
        print(f"[WARN] 角色提取失败（**未产出**，不写库）: {result.error}")
        return None

    # 解析
    raw = result.text.strip()
    raw = re.sub(r"^```json\s*", "", raw, flags=re.MULTILINE)
    raw = re.sub(r"```\s*$", "", raw, flags=re.MULTILINE)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start != -1 and end != -1:
            # v6.62.6（09-09）修潜在崩溃：这行原本**未包 try**——截断响应恰好满足
            # 「找到 { 且找到 }」（末尾 } 来自更早的嵌套对象）却切不出合法 JSON 时，
            # JSONDecodeError 会穿出本函数、经 concurrent_extract 冒泡把 step01 打挂。
            # 同文件另两个提取器（asset_extractor 的场景/道具）都正确包了 try，
            # 只有这里漏了。行为对齐：解析不出就 WARN + 返回空表。
            try:
                data = json.loads(raw[start:end + 1])
            except json.JSONDecodeError:
                print(f"[WARN] 角色提取 JSON 解析失败（截断或结构损坏；**未产出**，不写库）")
                return None
        else:
            print(f"[WARN] 角色提取 JSON 解析失败（**未产出**，不写库）")
            return None

    chars = data.get("characters", [])
    # B2 修复（08-11）：角色名规范化 + 去重（strip/剥尾部标点/全角归一/相似合并）。
    # 此前「杨旭」「杨旭。」被注册成双角色，character_bank 双 key、肖像分裂。
    chars = _dedup_characters(chars)
    _ensure_face_shape(chars, bank)
    print(f"[INFO] 提取到 {len(chars)} 个角色: {[c.get('identifier', '?') for c in chars]}")
    return chars


# ========================================================================
# 脸型词补齐（v1.1）
#
# 脸型库（.aiVideo/skills/portrait-mastery §2）要求每个角色 static_features 含脸型词，
# 跨章锁脸防变脸。但角色提取 prompt 的脸型规则只对新角色生效——已知角色
# 首次注册时 static_features 已锁定（CharacterBank update_dynamic_features
# 注释明确 static 不覆盖）。这里按角色名/特征关键词确定性映射，给已知角色
# 的 static_features 补脸型词（若已含脸型词则跳过，幂等）。
# ========================================================================

# 角色名/特征关键词 → 脸型词（气质→脸型映射，与 portrait-mastery §2 face-shapes 一致）
# 通用化（v6.62）：移除原"听香/刺客/肖管事"等小说特化项——角色名应来自 character_bank 的
# static_features（LLM 提取或人工登记），不在此处硬编码；此处只保留通用身份/特征关键词。
_FACE_SHAPE_MAPPING = (
    # 特征关键词兜底（按身份/气质，新角色也能命中）
    ("少女", "杏圆脸，圆润柔和的脸型，大而清澈的杏眼"),
    ("女子", "鹅蛋脸，柳叶眉，眉眼含情"),
    ("老妇", "皱纹遍布，面色蜡黄"),
    ("杀手", "细长丹凤眼，眼尾上挑，眼神冷冽"),
    ("刺客", "细长丹凤眼，眼尾微微上扬，眼神清冷警觉"),
    ("丫鬟", "圆脸，眉眼清秀，稚气未脱"),
    ("妖妃", "眼尾明显上挑，尖下巴，眉眼妩媚"),
    ("宠姬", "眼尾微挑，尖下巴，眉眼娇媚"),
    ("闺秀", "修长鹅蛋脸，高鼻梁，清晰下颌线"),
    ("村姑", "雀斑脸，自然雀斑，真实素颜，清冷文艺"),
)

# 脸型词命中检测（static_features 已含脸型词则跳过）
_FACE_SHAPE_HINTS = (
    "系脸", "猫系", "鹿系", "狐系", "天鹅脸", "雀斑脸", "鹅蛋脸",
    "丹凤眼", "杏圆脸", "杏眼",  # v6.50 人类五官词（替换 X系脸 比喻后的新核心词）
    "瓜子脸", "圆脸", "方脸", "长脸", "小脸", "菱形脸", "心形脸",
    "国字脸",  # B1 默认 male 脸型词，须进 HINTS 防二次叠加
)

# 默认脸型兜底（B1 修复 08-10）：新角色名字/特征关键词都不在 _FACE_SHAPE_MAPPING、
# LLM 又漏写脸型词时，按性别给一个确定性默认脸型——否则该角色 static_features
# 无脸型词就永久固化（register_character 锁定 static），跨章无法补救，肖像变脸。
# 值=脸型核心词（合并时只取核心词，避免与已有 static 描述重复堆叠）。
_DEFAULT_FACE_SHAPES = {
    "male": "国字脸",
    "female": "鹅蛋脸",
    "": "方脸",
}


def _ensure_face_shape(chars: list[dict], bank: CharacterBank) -> None:
    """给角色 static_features 补脸型词（已知角色复用 static_features 时）.

    - 已含脸型词（_FACE_SHAPE_HINTS）→ 跳过（幂等）
    - 名字匹配 _FACE_SHAPE_MAPPING → 用映射脸型词
    - 名字不匹配但特征关键词命中 → 追加映射脸型词
    - **都未命中（B1 兜底）→ 按性别补默认脸型**（male→国字脸、female→鹅蛋脸）
    只改内存 chars（script_result.json 的 characters），不改 CharacterBank
    static_features（首次锁定语义保留）；新角色由提取 prompt 规则直接生成，
    兜底在 extract_characters→_ensure_face_shape 于 register_character 之前生效。
    """
    for c in chars:
        sf = (c.get("static_features") or "").strip()
        ident = (c.get("identifier") or "").strip()
        if any(h in sf for h in _FACE_SHAPE_HINTS):
            continue  # 已有脸型词
        # 名字精确匹配
        matched = False
        for name, face in _FACE_SHAPE_MAPPING:
            if ident == name:
                c["static_features"] = _merge_face_shape(sf, face)
                matched = True
                break
        if matched:
            continue
        # 特征关键词兜底（名字未匹配时）
        for name, face in _FACE_SHAPE_MAPPING:
            if name != ident and name in f"{ident}{sf}":
                c["static_features"] = _merge_face_shape(sf, face)
                break
        else:
            # B1 最终兜底：名字/特征都不匹配 → 按性别补默认脸型
            gender = (c.get("gender") or "").strip().lower()
            default_face = _DEFAULT_FACE_SHAPES.get(gender, _DEFAULT_FACE_SHAPES[""])
            c["static_features"] = _merge_face_shape(sf, default_face)


def _merge_face_shape(sf: str, face: str) -> str:
    """把脸型词合并进 static_features（幂等、去重）."""
    if not sf:
        return face
    if face in sf:
        return sf
    # 脸型词放最前（人脸优先）
    return f"{face}，{sf}"