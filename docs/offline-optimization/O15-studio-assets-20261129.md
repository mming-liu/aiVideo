# O15 studio 资产页：章节场景/道具 + 全局人物图（2026-11-29）

> 只读展示，不改生成链、不改判据、0 模型调用。页面仍是本机 `python tools/studio_server.py --receipt …`。

## 1. 目标

审校工作台原先只展示分镜帧、视频、语音与成片，**场景/道具/人物三类资产图无处可看**。
本次在页面新增「资产」页，按归属分组：

- **本章场景**：`scenes_bank` 里 `first_chapter ≤ 当前章 ≤ last_chapter` 的条目，展示 wide/near/side；
- **本章道具**：`props_bank` 同口径，展示白底 `prop.png`；
- **全局人物图**：`characters_bank` 全书共享肖像（front/base/face/side/back），换章不重置。

其它章节登记的场景/道具折叠在「其它章节」里，避免把第 1 章页面撑成全书总表。

## 2. 基线与数据源（已核对）

| 项 | 事实 |
|---|---|
| 库文件 | `output/<小说>/global/{scenes_bank,props_bank,characters_bank}/*.json` + 每条目子目录图片 |
| 归章字段 | 场景/道具条目的 `first_chapter` / `last_chapter`（注册与复用时由 bank 维护） |
| 图片字段 | 场景 `wide_image*`/`near_image*`/`side_image*`；道具 `image*`；人物 `portraits.<view>.path` |
| 画风判据 | `SceneAssetsBank.resolve_scene` / `PropAssetsBank.resolve_prop` / `CharacterBank.resolve_portraits`（逐图 `*_image_video_style`，与 step02a/02b 同源） |
| 媒体白名单 | 原实现只放行 `<chapter>` 目录；资产图在 `global/` 下，必须显式放行三个库目录 |

生产现场核对（第 1 章）：场景 2（1 有图）/ 道具 6（3 有图）/ 人物 7（全部有肖像），共 34 张图，其中 4 张当前 `VIDEO_STYLE=gufeng` 下可用（其余为 `legacy_unstamped`，如实显示不隐藏）。

## 3. 改动

### 3.1 后端 `tools/studio_server.py`

- `Studio.asset_banks()`（`schema=studio.assets/1`，`read_only=true`，`provider_calls=0`）：
  - 三个库分别 `load(read_only=True)`，**一个库坏掉不影响另外两个**（`errors` 逐库上报 `BankLoadError.reason`）；
  - 每条目输出 `kind / asset_id / first_chapter / last_chapter / in_chapter` 与逐图记录
    `{path,url,exists,bytes,usable,reason}`；
  - 逐图 `usable/reason` 直接取 bank 的解析结果，本模块不重写画风判据；
  - 人物同一路径的多视图（`front` 与 `base`）合并为一条并记 `aliases`，避免同图重复展示；
  - 附带 `style{current,strict}`、`banks{load_state}`、`script_refs{scenes,props,characters}`、`counts`。
- `Studio.asset_bank_roots()`：三个库目录的唯一来源，供 `/media` 白名单复用。
- `Studio.asset_digest()`：只 `stat` 库文件与库目录（不解析 JSON），作为 `overview.asset_digest`
  让 5 秒轮询能感知新图/新条目（图片记录不塞进 overview）。
- `do_GET` 新增 `/api/assets`；`_media` 白名单由「仅 chapter」改为「chapter + 三个库目录」，
  越界仍 403（`global/` 下的 `style_bank` 与小说根目录都不放行）。
- 排序统一按资产编号（S01/P01/C01…），无编号的排在后面。

### 3.2 前端 `tools/studio_ui/index.html`

- 新增标签「资产」（`#assets` 可深链；标签切换写 `location.hash`）。
- 卡片：名称 + 编号 + 章节区间（人物为「全局」/「全局 · 本章出镜」）+ 画风徽标
  （`画风一致` / `旧图无画风标记 n/m` / `画风不一致` / `画风未设` / `无资产图`）。
- 缩略图点击在新标签页打开 `/media?path=…`（与首尾帧同一入口，支持 Range）。
- 库读取失败单独一张卡列出 `bank/reason/path/message`，其余分组照常渲染。
- `renderTabs` 只对真正的阶段步骤显示可用性圆点，资产/审片/费用不再显示灰点。

## 4. 验收（离线，无模型调用）

| 检查 | 命令 | 结果 |
|---|---|---|
| 服务端 + HTTP + 页面函数 | `python -m pytest tests/tools/test_studio_server.py -q` | **40 passed** |
| Lint | `python -m ruff check tools/studio_server.py tests/tools/test_studio_server.py` | All checks passed |
| 仓库卫生 | `python tools/workspace_size_audit.py --check-hygiene` | 全项 ok（无散落文件/断链/棘轮未涨） |
| 真实现场 | `GET /api/assets`（第 1 章） | `schema=studio.assets/1`，34 图 / 4 可用，`style=gufeng` |
| 页面 | headless Edge 截图 `#assets` | 三个分组、章节徽标与画风徽标按预期渲染；`#review` 无回归 |

新增用例覆盖：按 `first/last_chapter` 归章（本章/后章各一）、逐图 `legacy_unstamped` 不放行、
坏库不影响其它库、缺库时**只读不建目录**、`/media` 放行三个库且拒绝 `style_bank`/小说根、
overview 的 `asset_digest`、页面真实函数的章节与徽标文案（node 执行）。

## 5. 边界与未覆盖

- 只读：本页没有任何写库、重生成或删除入口；不改变 step02a/02b 的参考图选择与画风判据。
- 只展示**当前采纳章**的归属视图；跨章汇总（全书资产总表）不在本次范围。
- 资产图缺失不会自动补生成；页面只把缺口标成 `无资产图`，补图仍走 step02a。
- 用户口述页面名记为「thhp」，按项目内唯一页面（studio 审校工作台）实现；若另有所指，需要再确认。
