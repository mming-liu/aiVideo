"""对话标记检测 — 供 timecode.py 与 shot_tts.py 共用（code-audit 08-01 #2）。

历史问题：旧版标记含半角冒号 `:` 和破折号 `——`，中文叙事散文里二者极常见，
导致大量"纯旁白"镜头被误判为"有对话"——timecode 走字数估时而非固定 4s，
shot_tts 仍旧生成配音，与"去旁白只留对话"的目标相悖。

现收紧为真实对话引号 + 全角冒号 `：`；半角冒号与破折号不再判定为对话。
"""

import re
from typing import Optional, List


# 真正的对话标记：全角冒号 + 各类成对/全角引号
_DIALOGUE_MARKERS = (
    "：",          # 全角冒号（“他说：”）
    '"', "'",      # 半角引号
    "“", "”",      # 全角双引号
    "‘", "’",      # 全角单引号
    "「", "」",     # 直角双引号
    "『", "』",     # 直角单引号
)


def has_dialogue(text: str) -> bool:
    """判断文本是否含真实对话（引号或全角冒号）。

    精确版本：不含半角冒号 `:` 与破折号 `——`，避免叙事散文被误判为对话。
    """
    if not text:
        return False
    return any(marker in text for marker in _DIALOGUE_MARKERS)


# 说话人检测（从「说话人道：台词」格式中识别角色名）。
# 原实现位于 step03_tts_audio/shot_tts.py（step03 已孤儿），2026-08-09 下沉到
# shared/dialogue.py 统一供给，避免 prompt_builder 反向依赖 step03（审计 P0-1）。
# 2026-08-09 追加：合并 step01 validation._extract_speaker 的增强（角色库精确名优先
# + 剥离尾部说话动词），使 shared/dialogue 成为全项目唯一说话人检测实现。
_SPEAKER_PATTERNS = (
    # 匹配 "XXX道：" / "XXX说：" / "XXX问道" 等，0-4个中文字符的动作描写
    r"^([一-龥]{1,4})(?:[^一-龥]{0,4})?(?:道|说|问|答|喊|叫|叹|怒|笑|哭|喝|骂|低声道|低声说|低声问道|低声笑道|笑道|冷笑道|急道|忙道|冷声道|朗声道|轻声道)[:：]",
    # 备用简化模式
    r"^([^\s，。,]{1,4})(?:道|说|问|答|喊|叫|叹|怒|笑|哭|喝|骂)[:：]",
)
# 尾部说话动词剥离：正则可能把「喊道/扬声道/颤声道」的动词部分误纳入说话人名
_SPEAKER_TRAIL_VERB_RE = re.compile(
    r'(?:扬|怒|颤|冷|漫|惊|厉|高|低|轻|重|急|缓)?声?(?:道|说|喊|喝|叫|问|答|叹|曰)$')



_NARRATION_LABEL_RE = re.compile(r"^\s*(?:旁白|画外音|内心旁白)\s*[:：]\s*")


# ---------------------------------------------------------------------------
# 头部说话人前缀（`张十三道：台词`）的**无角色表**判据（2026-12-07 下沉）。
#
# 为什么在 shared：`timecode._estimate_duration` 必须知道「口播正文从哪儿开始」
# （TTS 不念「某某道：」，把它算进发声字数是凭空多算 1s+），而 timecode 在
# `plan_feasibility` 的**下层**——反向 import 会成环。判据只依赖文本本身，
# 放这里才能让估时与台词拆分共用同一份规则（`plan_feasibility_parts.voice_represent`
# 以同名私有别名 re-export，调用方无需改动）。
# ---------------------------------------------------------------------------
#: 说话人前缀头部**不得**包含的标点：子句/句末标点出现在头部 ⇒ 冒号前是台词正文
#: （"且慢，我告诉你"），不是说话人——说话人名不含这些标点。破折号/引号/括号
#: 不在此列（"张十三（低声）道："合法）。
_SPEAKER_PREFIX_FORBIDDEN_PUNCT = "，。！？…；、,;.!?"

#: 说话人名上限：超过这个长度的「前缀」是叙述句，不是名字。
_SPEAKER_PREFIX_MAX_HEAD = 12


def is_speaker_prefix_head(head: str) -> bool:
    """头部文本是否够格当**说话人前缀**：非空、≤12 字、无子句/句末标点."""
    head = str(head or "").strip()
    return bool(head) and len(head) <= _SPEAKER_PREFIX_MAX_HEAD and not any(
        ch in _SPEAKER_PREFIX_FORBIDDEN_PUNCT for ch in head)


def split_speaker_prefix(text: str) -> tuple:
    """`张十三道：台词` → `("张十三道：", "台词")`；无头部说话人前缀 → `("", text)`.

    只认头部短前缀（说话人名 ≤12 字）——台词正文里更深的冒号（"且慢，我告诉你：
    走开。"）不是前缀，留在正文里，否则切分估时会把它错当成每段都要重复的开销。
    头部含子句/句末标点的一律**不是**说话人前缀（"且慢，我告诉你"不是人名）。
    """
    text = str(text or "")
    m = re.split(r"[:：]", text, maxsplit=1)
    if len(m) == 2 and is_speaker_prefix_head(m[0]):
        return m[0] + "：", m[1]
    return "", text


def strip_narration_label(text: str) -> str:
    """去掉“旁白：/画外音：”等**不播出**标签；时长与 TTS 正文共用."""
    return _NARRATION_LABEL_RE.sub("", (text or "").strip()).strip()


def strip_speaker_prefix(narration: str,
                         characters: Optional[List[dict]] = None) -> str:
    """Return only the spoken line, removing 「角色+说话动词+：」 prefix."""
    text = (narration or "").strip()
    if not text:
        return ""
    # 与身份解析（speaker_prefix）同一规则：只剥离**合法发言前缀**（完整角色名 + 言语动词 + 冒号）。
    # 不再回退宽松的 detect_speaker / _SPEAKER_PATTERNS——那会把「甲想到一句话：……」的
    # 叙述标签当成发言剥掉，只留下后半句，而身份入口又判它无说话人。
    explicit = _speaker_prefix_match(text, characters)
    if explicit:
        return text[explicit[1]:].strip()
    return text


def detect_speaker(narration: str, characters: Optional[List[dict]] = None) -> Optional[str]:
    """从叙述文本中检测说话人角色名.

    检测逻辑：
    1. 优先用角色库里的精确名（避免把「惊叫/颤声」等动词修饰语误当说话人）
    2. 匹配 "XXX道："、"XXX说："等对话格式
    3. 匹配 "XXX笑道："、"XXX怒道："等带情感词的情况
    4. 剥离尾部说话动词（「庄丁喊」→「庄丁」）

    Args:
        narration: 台词文本
        characters: 角色列表（含 identifier 字段），用于验证说话人是已知角色

    Returns:
        说话人角色名，未检测到返回 None
    """
    if not narration:
        return None

    # 角色名列表（按长度降序，优先匹配更长名字）
    char_names = [c.get("identifier", "") for c in characters or [] if c.get("identifier")]
    char_names = sorted(char_names, key=len, reverse=True)

    # 1. 角色库精确名优先（与 validation._extract_speaker 增强一致）
    if char_names:
        for cid in char_names:
            if narration.startswith(cid):
                return cid

    # 2. 对话格式匹配（增强版正则，支持动作+说话混合）
    for pattern in _SPEAKER_PATTERNS:
        match = re.match(pattern, narration)
        if match:
            speaker = match.group(1)
            # 验证匹配到的确实是角色名
            if char_names:
                for char_name in char_names:
                    if char_name in speaker or speaker in char_name:
                        return char_name
                if speaker in char_names:
                    return speaker
            else:
                return speaker  # 无角色库时直接返回匹配结果

    # 3. 尝试在文本开头找角色名（动作+说话）
    for char_name in char_names:
        if narration.startswith(char_name) or narration[:6].find(char_name) >= 0:
            if any(v in narration[len(char_name):len(char_name)+3] for v in ["道", "说", "问", "笑", "怒", "哭"]):
                return char_name

    return None

#: 名字之后的言语标记：可选修饰/声 + 言语动词（可带"道/说"尾）+ 冒号。
#: 例："张十三道："、"张十三低声道："、"张十三说道："、"张十三问道："。
_SPEECH_TAIL = (r"(?:[低轻冷沉颤扬怒笑急缓朗慢]*声?)?"
                r"(?:道|说|问|答|喊|叫|叹|喝|骂|曰)(?:道|说)?[：:]")


def is_narrator_identity(name) -> bool:
    """旁白保留身份的唯一判定（大小写不敏感）：角色表与旁白合同共用这一处。

    `narrator` / `Narrator` / `NARRATOR` 都指叙述者，不能是真实人物的规范名或别名。
    """
    return str(name or "").strip().casefold() == "narrator"


def character_name_map(characters) -> dict[str, str]:
    """Map exact input names/declared aliases to unique character identifiers.

    Never merge characters by suffix or similarity. Invalid or ambiguous inventories
    fail before allocating voices; a duplicate identifier is ambiguous too.
    """
    names: dict[str, str] = {}
    identifiers: set[str] = set()
    for character in characters or []:
        if not isinstance(character, dict):
            raise ValueError("characters: expected character objects")
        ident = character.get("identifier", character.get("name"))
        if not isinstance(ident, str) or not ident.strip() or ident != ident.strip():
            raise ValueError("characters.identifier: expected nonempty exact name")
        if ident in identifiers:
            raise ValueError("characters: ambiguous duplicate identifier %r" % ident)
        identifiers.add(ident)
        aliases = character.get("aliases") or []
        alias_map = character.get("alias_map") or {}
        if not isinstance(aliases, list) or not isinstance(alias_map, dict):
            raise ValueError("characters.aliases/alias_map: expected list/object")
        if any(target != ident for target in alias_map.values()):
            raise ValueError("characters.alias_map: target must be identifier %r" % ident)
        for name in [ident, *aliases, *alias_map]:
            if not isinstance(name, str) or not name.strip() or name != name.strip():
                raise ValueError("characters.aliases: expected nonempty exact names")
            if is_narrator_identity(name):
                raise ValueError("characters: %r 是旁白保留身份，不能用于真实人物" % name)
            if name in names and names[name] != ident:
                raise ValueError("characters: ambiguous alias %r" % name)
            names[name] = ident
    return names


def canonical_character_name(name: str, characters, *, allow_unknown=False) -> str:
    names = character_name_map(characters)
    if name in names:
        return names[name]
    if allow_unknown:
        return name
    raise ValueError("characters: unknown role %r" % name)


def _speaker_prefix_match(text: str, characters):
    names = character_name_map(characters)
    for name in sorted(names, key=lambda value: (-len(value), value)):
        match = re.match("^" + re.escape(name) + _SPEECH_TAIL, text)
        if match:
            return names[name], match.end()
    return None


def speaker_prefix(text: str, characters: Optional[List[dict]] = None) -> Optional[str]:
    """只有**明确的说话人前缀**才算数（TTS 身份入口专用）.

    2026-10-31 复核 P2：

    - 必须出现 **言语动词 + 冒号**（"甲站在门边…"不是发言）；
    - 名字必须与角色表里的**完整身份**逐字相等——不做后缀/包含匹配。
      旧写法 `name.endswith(cid) or cid.endswith(name)` 会把"老王"和"王"、
      "张十三"和"十三"合并成同一个人；别名只能来自显式映射，不能靠字符串猜；
    - **没有角色表就返回 None**（不猜名字），由 TTS 身份入口报 `characters_missing`。

    不修改 detect_speaker：它还有别的消费者（timecode、校验），全局收紧会改变
    那些路径的判定。
    """
    s = (text or "").strip()
    if not s:
        return None
    match = _speaker_prefix_match(s, characters)
    return match[0] if match else None


__all__ = ["has_dialogue", "detect_speaker", "strip_speaker_prefix", "speaker_prefix",
           "is_speaker_prefix_head", "split_speaker_prefix"]
