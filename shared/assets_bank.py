"""跨章节场景/道具资产持久化模块.

提供两个持久化 Bank（镜像 CharacterBank 的四层模板：生成器 → 专用适配器 →
bank → registry）：
  - SceneAssetsBank: 场景资产（大场景图 + 近景功能场景图），跨章增量积累
  - PropAssetsBank: 道具资产（白底道具资产图），跨章增量积累

方法论来源（.aiVideo/references/ai-scene-prop-asset-guide.md）：
  1. 大场景（establishing）锁定地理/时间/天气色调/空间关系，是所有镜头的统一参考
  2. 近景功能场景从大场景派生，保持季节/光线/年代/风格一致
  3. 剧本道具提取 → 4. 道具资产图（棚拍白底，稳定贴图/视频生成基础）

数据布局:
  {OUTPUT_BASE}/<novel>/global/scenes_bank/
    scenes_bank.json          ← 场景注册表（含大场景/近景描述与图片路径）
    <identifier>/wide.png     ← 大场景建立镜头图（无人物）
    <identifier>/near.png     ← 近景功能场景图（从大场景派生，无人物）
  {OUTPUT_BASE}/<novel>/global/props_bank/
    props_bank.json           ← 道具注册表（含外观描述与资产图路径）
    <identifier>/prop.png     ← 道具资产图（棚拍白底）
"""

from copy import deepcopy
from pathlib import Path
from typing import Iterable

from shared.character_bank import (
    ASSET_CONTRACT_VERSION,
    BankLoadError,
    _bank_load,
    _contract_problem,
    current_video_style,
    normalize_video_style,
    resolve_style_state,
    style_reason_text,
    style_strict,
)

#: 场景/道具条目的画风判据文案（角色库文案里的“角色/锚点”不适用于资产图）.
_ASSET_REASON_TEXT = {
    "not_found": "场景/道具不存在",
    "asset_missing": "资产图不存在",
    "asset_corrupt": "资产图文件损坏或格式非法",
    "asset_digest_mismatch": "资产图摘要与登记不一致",
    "qc_rejected": "资产图质检未通过",
    "qc_call_failed": "资产图质检调用失败",
    "qc_needs_review": "资产图质检待人工复核",
    "qc_not_run": "资产图未完成视觉质检",
    "qc_stale": "资产图质检结论已失效",
    "qc_sidecar_unreadable": "资产图质检记录不可读",
    "qc_sidecar_invalid": "资产图质检记录结构非法",
    "qc_status_missing": "资产图质检记录缺少状态",
    "qc_verdict_inconsistent": "资产图质检结论自相矛盾",
}


def _sha256_path(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


def _prop_image_qc_problem(prop: dict, image_path: str) -> str:
    """解析端核对道具图存在性/摘要/有效 qc_passed 结论；返回问题码或空串."""
    p = Path(image_path)
    if not p.is_file() or p.stat().st_size <= 0:
        return "asset_missing"
    recorded_digest = str(
        prop.get("image_sha256") or prop.get("image_digest") or prop.get("sha256") or ""
    ).strip()
    if recorded_digest:
        actual = _sha256_path(p)
        if not actual or actual != recorded_digest:
            return "asset_digest_mismatch"
    suffix = p.suffix.lower()
    magic_ok = True
    if suffix == ".png":
        try:
            with open(p, "rb") as fh:
                magic_ok = fh.read(8) == b"\x89PNG\r\n\x1a\n"
        except OSError:
            magic_ok = False
    elif suffix in (".jpg", ".jpeg"):
        try:
            with open(p, "rb") as fh:
                magic_ok = fh.read(3) == b"\xff\xd8\xff"
        except OSError:
            magic_ok = False
    if not magic_ok:
        return "asset_corrupt"
    recorded_status = str(prop.get("image_qc_status") or "").strip()
    sidecar = p.with_name(p.stem + "_hallucination.json")
    if not sidecar.is_file():
        if recorded_status and recorded_status != "qc_passed":
            return recorded_status
        # 历史无 QC 记录资产：保持旧兼容；新生成链一律走 _qc_asset_image 写 sidecar。
        return ""
    try:
        import json
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception:
        return "qc_sidecar_unreadable"
    if not isinstance(data, dict):
        return "qc_sidecar_invalid"
    # R4.6 (P1-1 + P2-2/P2-3)：终局裁决统一先核验规则版本与图片身份，再读取旧裁决状态
    # （含库内 image_qc_status），避免旧规则下的 qc_rejected / qc_needs_review 绕过复检；
    # 缺 image.sha256 也视为身份缺失（qc_stale）进入复检。
    try:
        from shared.image_qc import current_qc_rule_version, qc_state as _qc_state
        expected_ver = current_qc_rule_version()
        recorded_ver = str(((data.get("frame") or {}).get("qc_rule_version")) or "").strip()
        if recorded_ver != expected_ver:
            return "frame_qc_rule_version_mismatch"
        recorded_img_sha = str(((data.get("image") or {}).get("sha256")) or "").strip()
        actual_sha = _sha256_path(p)
        if not recorded_img_sha or not actual_sha or actual_sha != recorded_img_sha:
            return "qc_stale"
    except Exception:
        return "qc_state_check_error"
    if recorded_status and recorded_status != "qc_passed":
        return recorded_status
    status = str(data.get("status") or "").strip()
    if status != "qc_passed":
        return status or "qc_status_missing"
    try:
        from shared.image_qc_parts.contract_and_sidecar import _sidecar_verdict_inconsistent
        if _sidecar_verdict_inconsistent(data):
            return "qc_verdict_inconsistent"
    except Exception:
        return "qc_verdict_check_error"
    try:
        state = _qc_state(p, expected_frame={"qc_rule_version": expected_ver})
        if not isinstance(state, dict) or str(state.get("status") or "") != "qc_passed":
            return str((state or {}).get("reason") or (state or {}).get("status") or "qc_stale")
    except Exception:
        return "qc_state_check_error"
    return ""


def _reason_text(reason: str) -> str:
    return _ASSET_REASON_TEXT.get(str(reason)) or style_reason_text(reason)


def _entry_style_usable(entry, *, current: str, strict: bool) -> tuple[bool, str]:
    """场景/道具条目能否在当前画风下复用（与角色库同一 `resolve_style_state`）.

    返回 `(usable, reason)`：`reason=""` = 带标记且一致；`style_mismatch` /
    `legacy_unstamped` 在 `strict=False` 下降级为可用但仍返回原因；
    `style_unknown` / `unsupported_contract` / `invalid_structure` 任何开关都不放行。
    """
    if not normalize_video_style(current):
        return False, "style_unknown"
    if not isinstance(entry, dict):
        return False, "invalid_structure"
    problem = _contract_problem(entry)
    if problem:
        return False, problem
    state = resolve_style_state(entry.get("video_style"), current=current, epoch="")
    if state == "ok":
        return True, ""
    return (not strict), state


_IMAGE_KEYS = ("wide", "near", "side")


def _image_field_prefix(key: str) -> str:
    """图片来源字段前缀：场景 `wide_image_*`；道具 `image_*`（key 本身已含 image）."""
    return key if key == "image" else f"{key}_image"


def image_style_record(entry: dict, key: str) -> dict:
    """条目内某张图的**来源标记**记录（不读条目级 video_style）.

    图片标记只能来自成功生成（`set_assets(source="generated")`）或显式迁移；
    注册文本描述时盖的“目标画风”不能证明目录里遗留图片的来源。
    缺字段时**不写入**对应键，让 `_contract_problem` 按“无标记/无版本”处理，
    而不是伪造一个 `None` 版本被判成结构非法。
    """
    if not isinstance(entry, dict):
        return {}
    prefix = _image_field_prefix(key)
    record: dict = {}
    style_key = f"{prefix}_video_style"
    version_key = f"{prefix}_asset_contract_version"
    if style_key in entry:
        record["video_style"] = entry.get(style_key)
    if version_key in entry:
        record["asset_contract_version"] = entry.get(version_key)
    return record


def _image_state(entry: dict, key: str, *, current: str, strict: bool) -> tuple[bool, str]:
    return _entry_style_usable(image_style_record(entry, key),
                               current=current, strict=strict)


def _stamp_generated_image(entry: dict, key: str, *, style: str | None) -> None:
    """只在**成功生成**后给图片盖来源标记；复用/迁移路径不得调用."""
    target = normalize_video_style(style) if style is not None else current_video_style()
    if not target:
        return
    prefix = _image_field_prefix(key)
    entry[f"{prefix}_video_style"] = target
    entry[f"{prefix}_asset_contract_version"] = ASSET_CONTRACT_VERSION



def _book_global_dir() -> Path:
    """本书跨章节共享目录（统一路径来源: shared/paths.py）."""
    from shared.paths import global_dir
    return global_dir()


def _next_asset_id(entries: dict, prefix: str) -> str:
    """为资产分配编号（S01/C01/P01），按注册顺序递增.

    扫描已有条目的 asset_id，取最大序号 +1。缺 asset_id 的旧条目按出现顺序补号，
    补号与返回的新编号都计入已用集合，避免撞号（修复 2026-08-14：旧版补号后
    max_n 不更新，新条目会与刚补号的旧条目返回同一编号）。
    """
    used = set()
    max_n = 0
    for ident, entry in entries.items():
        aid = (entry or {}).get("asset_id", "")
        num = None
        if aid and aid.startswith(prefix):
            try:
                num = int(aid[len(prefix):])
            except ValueError:
                num = None
        if num is not None:
            used.add(num)
            max_n = max(max_n, num)
        else:
            # 旧条目无编号 / 编号非数字 → 补号（不占用已用编号）
            n = 1
            while n in used:
                n += 1
            used.add(n)
            max_n = max(max_n, n)
            entries[ident]["asset_id"] = f"{prefix}{n:02d}"
    n = 1
    while n in used:
        n += 1
    return f"{prefix}{n:02d}"


# ---------------------------------------------------------------------------
# 场景名↔地点 模糊匹配辅助
# ---------------------------------------------------------------------------

def _longest_common_substr_len(a: str, b: str) -> int:
    """计算两个字符串的最长公共连续子串长度（中文字符按单个字符计）.

    用于场景名（如"照月湾小舟"）↔ 镜头 location（如"云河镇照月湾"）的
    模糊匹配。单纯双向子串（src in loc or loc in src）会漏掉两个都只含
    共同片段的情况："照月湾小舟" 与 "云河镇照月湾" 互为超集/子集不成立，
    但共同连续子串"照月湾"（3字）足以确认是同一地点。
    """
    if not a or not b:
        return 0
    # 较短的串作为滑动基准，减少 DP 开销
    if len(a) > len(b):
        a, b = b, a
    best = 0
    for start in range(len(a)):
        for end in range(start + best, len(a) + 1):
            seg = a[start:end]
            if seg in b:
                best = len(seg)
            else:
                break
    return best


def scene_matches_location(scene_src: str, loc: str, min_len: int = 2) -> bool:
    """判断场景匹配源（场景名/别名/location）与镜头 location 是否同一地点.

    min_len: 公共连续子串的最小长度。默认 2 字——地名公共片段 ≥2 字即可
    确认同一地点（如"照月湾"3字命中），1 字太弱（"湾"到处都有）容易误配。
    命中任一场景匹配源即返回 True。
    """
    if not scene_src or not loc:
        return False
    if scene_src in loc or loc in scene_src:
        return True  # 完整子串（旧逻辑保留，最快路径）
    return _longest_common_substr_len(scene_src, loc) >= min_len


# ---------------------------------------------------------------------------
# SceneAssetsBank
# ---------------------------------------------------------------------------

_EMPTY_SCENES: dict = {
    "scenes": {},
    "meta": {"last_updated_chapter": 0, "total_scenes": 0},
}


def _validate_scenes_payload(payload) -> dict:
    """场景库结构校验；非法时抛 `BankLoadError(invalid_structure)`."""
    if not isinstance(payload, dict):
        raise BankLoadError("scenes_bank.json", "invalid_structure", "顶层必须是对象")
    scenes = payload.get("scenes", {})
    if not isinstance(scenes, dict):
        raise BankLoadError("scenes_bank.json", "invalid_structure", "scenes 必须是对象")
    for ident, entry in scenes.items():
        if not isinstance(entry, dict):
            raise BankLoadError("scenes_bank.json", "invalid_structure",
                                f"场景 {ident!r} 的条目必须是对象")
    meta = payload.get("meta", {})
    if not isinstance(meta, dict):
        raise BankLoadError("scenes_bank.json", "invalid_structure", "meta 必须是对象")
    loaded = dict(payload)
    loaded["scenes"] = scenes
    loaded.setdefault("meta", {"last_updated_chapter": 0, "total_scenes": 0})
    return loaded


class SceneAssetsBank:
    """跨章节场景资产（大场景 + 近景）持久化."""

    def __init__(self, bank_dir: str | None = None):
        if bank_dir:
            self._bank_dir = Path(bank_dir)
        else:
            from shared.paths import scenes_bank_dir
            self._bank_dir = scenes_bank_dir()
        self._bank_path = self._bank_dir / "scenes_bank.json"
        self._data: dict = deepcopy(_EMPTY_SCENES)
        #: 最近一次 `load()` 的结果：`unloaded` / `ok` / `missing` / 结构化失败原因
        self.load_state: str = "unloaded"

    # -- 读写 ----------------------------------------------------------------

    def load(self, *, read_only: bool = False) -> dict:
        """从磁盘加载场景库；不存在返回空结构.

        `read_only=True`：查询/预检专用——**不建目录、不保存、不盖章**；文件缺失
        返回空库并把 `load_state` 置为 `"missing"`；JSON 损坏、结构非法或不可读
        抛 `BankLoadError`（带 `reason`），不静默降级。
        默认 `read_only=False` 保持历史容错与目录创建语义。
        """
        result = _bank_load(self._bank_path, read_only=read_only,
                            validator=_validate_scenes_payload, empty=_EMPTY_SCENES)
        self._data = result["data"]
        self.load_state = result["state"]
        if not read_only:
            self._bank_dir.mkdir(parents=True, exist_ok=True)
        return self._data

    def save(self) -> None:
        """原子写入：先写 .tmp 再 rename，防止写入中断损坏 bank."""
        self._data["meta"]["total_scenes"] = len(self._data.get("scenes", {}))
        # **统一失败出口**（复核之九 P2 的同一责任范围）：目录创建、临时写入、替换三步
        # 一起进异常边界，写盘走共享的 `atomic_dump_json`。旧写法把 `mkdir` 留在 try 之外。
        try:
            self._bank_dir.mkdir(parents=True, exist_ok=True)
            from shared.json_io import atomic_dump_json
            atomic_dump_json(self._bank_path, self._data, ensure_ascii=False, indent=2)
        except (OSError, ValueError, TypeError) as e:
            print(f"[bank] 保存场景资产库失败（**盘上文件原样保留**）: {e}")

    # -- 查询 ----------------------------------------------------------------

    def has_scene(self, identifier: str) -> bool:
        """场景是否已在 bank 中."""
        return identifier in self._data.get("scenes", {})

    def get_scene(self, identifier: str) -> dict | None:
        """获取场景条目，不存在返回 None."""
        return self._data.get("scenes", {}).get(identifier)

    def get_all_identifiers(self) -> list[str]:
        """返回所有已注册场景名."""
        return list(self._data.get("scenes", {}).keys())

    def get_asset_dir(self, identifier: str) -> Path:
        """返回场景资产目录（如 scenes_bank/照月湾小舟/）."""
        return self._bank_dir / identifier

    def get_wide_image(self, identifier: str) -> str | None:
        """返回大场景图路径，不存在返回 None."""
        scene = self.get_scene(identifier)
        if not scene:
            return None
        p = scene.get("wide_image", "")
        if p and Path(p).exists():
            return p
        # 兼容直接文件名（首帧锁定后立即重读 bank 时）
        default = self.get_asset_dir(identifier) / "wide.png"
        if default.exists():
            return str(default.resolve())
        return None

    def get_near_image(self, identifier: str) -> str | None:
        """返回近景功能场景图路径，不存在返回 None."""
        scene = self.get_scene(identifier)
        if not scene:
            return None
        p = scene.get("near_image", "")
        if p and Path(p).exists():
            return p
        default = self.get_asset_dir(identifier) / "near.png"
        if default.exists():
            return str(default.resolve())
        return None

    def get_side_image(self, identifier: str) -> str | None:
        """返回侧面全景图路径（v6.23 多视图），不存在返回 None."""
        scene = self.get_scene(identifier)
        if not scene:
            return None
        p = scene.get("side_image", "")
        if p and Path(p).exists():
            return p
        default = self.get_asset_dir(identifier) / "side.png"
        if default.exists():
            return str(default.resolve())
        return None

    def resolve_scene(self, identifier: str, *, style: str | None = None) -> dict:
        """按画风解析场景资产是否可复用；返回 `{ok, reason, video_style, strict, images, rejected}`.

        **逐图判定**：条目的 `video_style` 只是目标画风，不能证明目录里遗留图片的
        来源；每张图必须有 `*_image_video_style`（只能由成功生成或显式迁移写入）。
        判据与角色库同源：`legacy_unstamped` / `style_mismatch` 默认拒收；
        `ASSET_STYLE_STRICT=0` 时降级放行但返回 `strict=False` 与原因；
        `style_unknown` / 合同版本过高 / 结构非法任何开关都不放行。
        """
        current = normalize_video_style(style) if style is not None else current_video_style()
        strict = style_strict()
        base = {"identifier": identifier, "video_style": current, "strict": strict}
        scene = self.get_scene(identifier)
        if not scene:
            return {**base, "ok": False, "reason": "not_found",
                    "message": _reason_text("not_found"), "images": {}, "rejected": []}
        if not isinstance(scene, dict):
            return {**base, "ok": False, "reason": "invalid_structure",
                    "message": _reason_text("invalid_structure"), "images": {},
                    "rejected": []}
        getters = {"wide": self.get_wide_image, "near": self.get_near_image,
                   "side": self.get_side_image}
        images: dict[str, str] = {}
        rejected: list[dict] = []
        for key in _IMAGE_KEYS:
            path = getters[key](identifier)
            if not path:
                continue
            usable, reason = _image_state(scene, key, current=current, strict=strict)
            if not usable:
                rejected.append({"view": key, "reason": reason})
                continue
            images[key] = path
        if not images:
            reason = rejected[0]["reason"] if rejected else "asset_missing"
            return {**base, "ok": False, "reason": reason,
                    "message": _reason_text(reason), "images": {},
                    "rejected": rejected}
        reason = rejected[0]["reason"] if rejected else ""
        return {**base, "ok": True, "reason": reason,
                "message": _reason_text(reason) if reason else "",
                "images": images, "rejected": rejected}

    def get_all_assets_as_registry(self, *, style: str | None = None) -> dict:
        """导出 ViMax 兼容的 scene_assets_registry dict（只含画风可复用的图片）.

        格式: {identifier: {wide: {path, description}, near: {path, description}}}
        每张图都要过来源判据；`style` 缺省读 `VIDEO_STYLE`，读不到时返回空表
        （明确失败，不把来源不明的资产注入 prompt）。
        """
        current = normalize_video_style(style) if style is not None else current_video_style()
        registry = {}
        for ident in sorted(self._data.get("scenes", {})):
            resolved = self.resolve_scene(ident, style=current)
            if not resolved.get("ok"):
                continue
            assets = {}
            for key, label in (("wide", "大场景建立镜头"), ("near", "近景功能场景")):
                p = (resolved.get("images") or {}).get(key)
                if p and Path(p).exists():
                    assets[key] = {"path": p, "description": f"{ident} {label}参考图"}
            if assets:
                registry[ident] = assets
        return registry

    # -- 修改 ----------------------------------------------------------------

    def register_scene(self, scene: dict, chapter_num: int) -> None:
        """注册或更新场景条目.

        scene: asset_extractor 返回的单个场景 dict（含 identifier/大场景描述/
        近景描述/地点/时间段等字段）。
        同一场景重复出现时：描述以最新为准，consistent_terms 累加去重，
        首次出现章节锁定不变，last_chapter 取最大。
        """
        ident = scene.get("identifier", "").strip()
        if not ident:
            return
        existing = self._data["scenes"].get(ident)
        if existing:
            for k in ("location", "time_of_day", "weather", "color_tone",
                      "wide_desc", "near_desc", "wide_prompt", "near_prompt"):
                if scene.get(k):
                    existing[k] = scene[k]
            terms = set(existing.get("consistent_terms", []) or [])
            terms.update(scene.get("consistent_terms", []) or [])
            existing["consistent_terms"] = sorted(terms)
            existing["last_chapter"] = max(existing.get("last_chapter", 0), chapter_num)
        else:
            entry = dict(scene)
            entry.setdefault("first_chapter", chapter_num)
            entry["last_chapter"] = chapter_num
            entry["consistent_terms"] = list(entry.get("consistent_terms", []) or [])
            # v6.23：资产编号（S01/S02... 按注册顺序自动分配，与中文名双轨）
            entry.setdefault("asset_id", _next_asset_id(self._data["scenes"], "S"))
            self._data["scenes"][ident] = entry

        self._data["meta"]["last_updated_chapter"] = max(
            self._data["meta"]["last_updated_chapter"], chapter_num
        )

    def set_assets(self, identifier: str, assets: dict, *, source: str = "reuse",
                   style: str | None = None,
                   stamp_views: "Iterable[str] | None" = None) -> None:
        """写入场景资产图路径；**只有 source="generated" 才盖图片来源标记**.

        `source="reuse"`（默认）只更新路径/描述——复用旧图不得补造画风来源；
        `source="generated"` 表示本轮确实按当前画风生成了这些图。`stamp_views`
        限定**本轮真正生成**的视图（缺省=assets 里的全部键）：只生成 wide 时
        不得把盘上已有的 near/side 一并盖章。
        """
        scene = self._data["scenes"].get(identifier)
        if not isinstance(scene, dict):
            return
        stampable = set(assets) if stamp_views is None else set(stamp_views)
        for key in _IMAGE_KEYS:
            if key not in assets:
                continue
            scene[f"{key}_image"] = assets[key].get("path", "")
            scene[f"{key}_image_desc"] = assets[key].get("description", "")
            if source == "generated" and key in stampable:
                _stamp_generated_image(scene, key, style=style)


# ---------------------------------------------------------------------------
# PropAssetsBank
# ---------------------------------------------------------------------------

_EMPTY_PROPS: dict = {
    "props": {},
    "meta": {"last_updated_chapter": 0, "total_props": 0},
}


def _validate_props_payload(payload) -> dict:
    """道具库结构校验；非法时抛 `BankLoadError(invalid_structure)`."""
    if not isinstance(payload, dict):
        raise BankLoadError("props_bank.json", "invalid_structure", "顶层必须是对象")
    props = payload.get("props", {})
    if not isinstance(props, dict):
        raise BankLoadError("props_bank.json", "invalid_structure", "props 必须是对象")
    for ident, entry in props.items():
        if not isinstance(entry, dict):
            raise BankLoadError("props_bank.json", "invalid_structure",
                                f"道具 {ident!r} 的条目必须是对象")
    meta = payload.get("meta", {})
    if not isinstance(meta, dict):
        raise BankLoadError("props_bank.json", "invalid_structure", "meta 必须是对象")
    loaded = dict(payload)
    loaded["props"] = props
    loaded.setdefault("meta", {"last_updated_chapter": 0, "total_props": 0})
    return loaded

# 别名去重时忽略的泛化词：单字类名/纯描述词（刀/利刃/寒光/车/船…）太泛，
# 不能作为「两件道具是同一件」的依据——否则 牛车 会误并入 马车。
_ALIAS_GENERIC_TERMS = frozenset({
    "刀", "刃", "利刃", "寒光", "冷光", "光", "银白", "金属", "锋利",
    "车", "船", "舟", "伞", "灯", "酒", "杯", "壶", "布", "帘",
})


class PropAssetsBank:
    """跨章节道具资产（白底资产图）持久化."""

    def __init__(self, bank_dir: str | None = None):
        if bank_dir:
            self._bank_dir = Path(bank_dir)
        else:
            from shared.paths import props_bank_dir
            self._bank_dir = props_bank_dir()
        self._bank_path = self._bank_dir / "props_bank.json"
        self._data: dict = deepcopy(_EMPTY_PROPS)
        #: 最近一次 `load()` 的结果：`unloaded` / `ok` / `missing` / 结构化失败原因
        self.load_state: str = "unloaded"

    # -- 读写 ----------------------------------------------------------------

    def load(self, *, read_only: bool = False) -> dict:
        """从磁盘加载道具库；不存在返回空结构.

        `read_only=True`：查询/预检专用——**不建目录、不保存、不盖章**；文件缺失
        返回空库并把 `load_state` 置为 `"missing"`；JSON 损坏、结构非法或不可读
        抛 `BankLoadError`（带 `reason`），不静默降级。
        默认 `read_only=False` 保持历史容错与目录创建语义。
        """
        result = _bank_load(self._bank_path, read_only=read_only,
                            validator=_validate_props_payload, empty=_EMPTY_PROPS)
        self._data = result["data"]
        self.load_state = result["state"]
        if not read_only:
            self._bank_dir.mkdir(parents=True, exist_ok=True)
        return self._data

    def save(self) -> None:
        """原子写入：先写 .tmp 再 rename，防止写入中断损坏 bank."""
        self._data["meta"]["total_props"] = len(self._data.get("props", {}))
        # **统一失败出口**（复核之九 P2 的同一责任范围）：目录创建、临时写入、替换三步
        # 一起进异常边界，写盘走共享的 `atomic_dump_json`（= 写临时文件 + 替换 + 失败清理）。
        # 旧写法把 `mkdir` 留在 try 之外 ⇒ 目录建不出来时抛 `OSError` 而不是"保存失败"。
        try:
            self._bank_dir.mkdir(parents=True, exist_ok=True)
            from shared.json_io import atomic_dump_json
            atomic_dump_json(self._bank_path, self._data, ensure_ascii=False, indent=2)
        except (OSError, ValueError, TypeError) as e:
            print(f"[bank] 保存道具资产库失败（**盘上文件原样保留**）: {e}")

    # -- 查询 ----------------------------------------------------------------

    def has_prop(self, identifier: str) -> bool:
        """道具是否已在 bank 中."""
        return identifier in self._data.get("props", {})

    def get_prop(self, identifier: str) -> dict | None:
        """获取道具条目，不存在返回 None."""
        return self._data.get("props", {}).get(identifier)

    def get_all_identifiers(self) -> list[str]:
        """返回所有已注册道具名."""
        return list(self._data.get("props", {}).keys())

    def get_asset_dir(self, identifier: str) -> Path:
        """返回道具资产目录（如 props_bank/背篓/）."""
        return self._bank_dir / identifier

    def get_asset_image(self, identifier: str) -> str | None:
        """返回道具资产图路径，不存在返回 None."""
        prop = self.get_prop(identifier)
        if not prop:
            return None
        p = prop.get("image", "")
        if p and Path(p).exists():
            return p
        default = self.get_asset_dir(identifier) / "prop.png"
        if default.exists():
            return str(default.resolve())
        return None

    def resolve_prop(self, identifier: str, *, style: str | None = None) -> dict:
        """按画风解析道具资产是否可复用；返回 `{ok, reason, video_style, strict, images}`.

        **逐图判定**：只认 `image_video_style`（成功生成或显式迁移写入），
        条目级 `video_style` 只是目标画风。`ASSET_STYLE_STRICT=0` 时降级放行但
        如实返回原因；`style_unknown` / 结构非法任何开关都不放行。
        """
        current = normalize_video_style(style) if style is not None else current_video_style()
        strict = style_strict()
        base = {"identifier": identifier, "video_style": current, "strict": strict}
        prop = self.get_prop(identifier)
        if not prop:
            return {**base, "ok": False, "reason": "not_found",
                    "message": _reason_text("not_found"), "images": {}, "rejected": []}
        if not isinstance(prop, dict):
            return {**base, "ok": False, "reason": "invalid_structure",
                    "message": _reason_text("invalid_structure"), "images": {},
                    "rejected": []}
        image = self.get_asset_image(identifier)
        if not image:
            return {**base, "ok": False, "reason": "asset_missing",
                    "message": _reason_text("asset_missing"), "images": {},
                    "rejected": []}
        image_problem = _prop_image_qc_problem(prop, image)
        if image_problem:
            reason_text = (_ASSET_REASON_TEXT.get(image_problem)
                           or style_reason_text(image_problem)
                           or f"资产图未通过校验（{image_problem}）")
            return {**base, "ok": False, "reason": image_problem,
                    "message": reason_text, "images": {},
                    "rejected": [{"view": "image", "reason": image_problem}]}
        usable, reason = _image_state(prop, "image", current=current, strict=strict)
        if not usable:
            return {**base, "ok": False, "reason": reason,
                    "message": _reason_text(reason), "images": {},
                    "rejected": [{"view": "image", "reason": reason}]}
        return {**base, "ok": True, "reason": reason,
                "message": _reason_text(reason) if reason else "",
                "images": {"image": image},
                "rejected": ([{"view": "image", "reason": reason}] if reason else [])}

    def get_all_assets_as_registry(self, *, style: str | None = None) -> dict:
        """导出 prop_assets_registry dict（只含画风可复用的图片）.

        格式: {identifier: {path, description}}；`style` 缺省读 `VIDEO_STYLE`，
        读不到时返回空表（明确失败，不把来源不明的资产注入 prompt）。
        """
        current = normalize_video_style(style) if style is not None else current_video_style()
        registry = {}
        for ident in sorted(self._data.get("props", {})):
            resolved = self.resolve_prop(ident, style=current)
            if not resolved.get("ok"):
                continue
            p = (resolved.get("images") or {}).get("image")
            if p and Path(p).exists():
                registry[ident] = {"path": p, "description": f"{ident} 道具资产参考图"}
        return registry

    # -- 修改 ----------------------------------------------------------------

    def _find_alias_conflict(self, ident: str, terms: list) -> str | None:
        """别名去重：新道具与既有道具是否同一件（仅 identifier 不同）.

        判据（任一命中即视为同一件）：
          1. 新 identifier 是既有道具的 consistent_term（别名）→ 明确同一件
          2. 既有 identifier 是新道具的 consistent_term（别名）→ 明确同一件
          3. 去泛化后别名交集非空（如 弯刀 vs 匕首 共享「匕首」）→ 强别名重叠

        返回应合并到的既有 identifier；无冲突返回 None。

        背景（08-16）：同一把刺客武器被 LLM 注册成「刺客弯刀」+「刺客匕首」两条，
        运行时按别名子串匹配会把两件道具参考图一起注入。identifier 精确去重拦不住
        （字符串不同），需要别名级判定。泛化词（刀/利刃/寒光…）不计入交集，防
        牛车/马车 这类共享「车」的不同道具被误并入。
        """
        new_terms = {t for t in (terms or []) if t}
        if not new_terms:
            return None
        for other_id, other in self._data["props"].items():
            if other_id == ident or not isinstance(other, dict):
                continue
            other_terms = {t for t in (other.get("consistent_terms", []) or []) if t}
            if not other_terms:
                continue
            # 强信号 1/2：一方 identifier 是另一方的别名
            if ident in other_terms or other_id in new_terms:
                return other_id
            # 强信号 3：去泛化后的别名交集非空
            specific = (new_terms & other_terms) - _ALIAS_GENERIC_TERMS
            if specific:
                return other_id
        return None

    def register_prop(self, prop: dict, chapter_num: int) -> None:
        """注册或更新道具条目.

        prop: asset_extractor 返回的单个道具 dict（含 identifier/appearance/
        consistent_terms 等字段）。
        同一道具重复出现时：外观以最新为准，consistent_terms 累加去重。
        别名强重叠（不同 identifier 但 consistent_terms 交集去泛化后非空）视为
        同一件，合并进既有条目而非新建（防 LLM 把同一武器注册成多条）。
        """
        ident = prop.get("identifier", "").strip()
        if not ident:
            return
        existing = self._data["props"].get(ident)
        is_alias_merge = False
        if not existing:
            alias_id = self._find_alias_conflict(ident, prop.get("consistent_terms", []))
            if alias_id:
                print(f"[bank] 道具「{ident}」与既有「{alias_id}」别名重叠视为同一件，"
                      f"忽略新建，并入既有条目")
                existing = self._data["props"].get(alias_id)
                is_alias_merge = True
        if existing:
            if is_alias_merge:
                # 别名吸收：canonical 条目为准——重复条目的外观/别名可能是幻觉
                # （弯刀的外观/别名是错的），不覆盖不并集，仅推进 last_chapter。
                existing["last_chapter"] = max(existing.get("last_chapter", 0), chapter_num)
            else:
                if prop.get("appearance"):
                    existing["appearance"] = prop["appearance"]
                terms = set(existing.get("consistent_terms", []) or [])
                terms.update(prop.get("consistent_terms", []) or [])
                existing["consistent_terms"] = sorted(terms)
                existing["last_chapter"] = max(existing.get("last_chapter", 0), chapter_num)
        else:
            entry = dict(prop)
            entry.setdefault("first_chapter", chapter_num)
            entry["last_chapter"] = chapter_num
            entry["consistent_terms"] = list(entry.get("consistent_terms", []) or [])
            # v6.23：道具编号（P01/P02... 按注册顺序自动分配）
            entry.setdefault("asset_id", _next_asset_id(self._data["props"], "P"))
            self._data["props"][ident] = entry

        self._data["meta"]["last_updated_chapter"] = max(
            self._data["meta"]["last_updated_chapter"], chapter_num
        )

    def set_asset(self, identifier: str, asset: dict, *, source: str = "reuse",
                  style: str | None = None) -> None:
        """设置道具资产图；**只有 source="generated" 才盖图片来源标记**.

        `source="reuse"`（默认）只更新路径/描述；复用旧图不得补造画风来源。
        """
        prop = self._data["props"].get(identifier)
        if not isinstance(prop, dict):
            return
        prop["image"] = asset.get("path", "")
        prop["image_desc"] = asset.get("description", "")
        meta = asset.get("ref_spec_meta")
        if isinstance(meta, dict):
            prop["ref_spec_meta"] = meta
        image_path = str(prop.get("image") or "").strip()
        if image_path and Path(image_path).is_file():
            digest = _sha256_path(Path(image_path))
            if digest:
                prop["image_sha256"] = digest
        if source == "generated":
            _stamp_generated_image(prop, "image", style=style)
