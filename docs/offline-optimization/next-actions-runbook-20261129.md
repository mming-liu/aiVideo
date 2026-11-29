# 下一步执行清单：ACL 重盘点 + 场景/道具画风迁移

> 适用基线：`ed9b4f3`；目标画风 `gufeng`；本书 `锦衣夜行`。
> 本文只提供**可复制执行的步骤**，不代表已授权执行：清理删除、ACL 授权、正式资产库写入都需要你逐项确认。
> 所有命令在仓库根目录、PowerShell 7（`pwsh`）下执行；Python 用项目默认解释器。

## 0. 通用变量与总边界

```powershell
cd C:\myFloders\git\aiVideo
$Repo   = (Get-Location).Path
$Book   = "锦衣夜行"
$GlobalDir = Join-Path $Repo "output\$Book\global"
$Stamp  = Get-Date -Format "yyyyMMdd_HHmmss"
$env:PYTHONIOENCODING = "utf-8"
```

总边界：

- **不批量取得所有权**；ACL 只按目录、小批、先授读权，逐批核对。
- **不自动删除 T3**；T3 是人工裁决区，自动清单只接受 T1/T2。
- **不盖未核实的图**：迁移声明必须逐图人工复核，不能按“文件存在”批量 stamp。
- **不写正式库前先备份**；迁移脚本只改 JSON 元数据，不动图片文件。
- 不触碰回收站、不做真实模型调用。

---

## 1. ACL 目录：恢复读权限 → 重新盘点 → 重新冻结

### 1.1 先取当前清单（只读）

```powershell
python tools\cleanup_test_artifacts.py --discover `
  --json-out ".tmp\acl_discovery_$Stamp.json"
```

提取 51 个“访问被拒绝、内容未知”的目录：

```powershell
$report = Get-Content ".tmp\acl_discovery_$Stamp.json" -Raw -Encoding UTF8 | ConvertFrom-Json
$dirs = @($report.tiers.T3 |
  Where-Object { $_.category -eq "unreadable_access_denied" } |
  ForEach-Object { $_.path })
$dirs | Set-Content ".tmp\acl_dirs_$Stamp.txt" -Encoding UTF8
"count=$($dirs.Count)  list=.tmp\acl_dirs_$Stamp.txt"
```

> 这 51 项目前只能记为“内容未知”，不是“0 B 空目录”；不要沿用旧删除结论。

### 1.2 管理员会话：先只授读权（推荐）

```powershell
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).
  IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { throw "请在管理员 PowerShell 中执行 1.2 / 1.3" }
```

对清单逐目录执行（**先不递归、不改所有者**）：

```powershell
Get-Content ".tmp\acl_dirs_$Stamp.txt" | ForEach-Object {
  icacls $_ /grant "$($env:USERNAME):(OI)(CI)R" /C | Out-Null
}
```

若某个目录仍拒绝（`icacls` 返回拒绝），逐个记录，**不要批量 `takeown`**：

```powershell
# 仅对确认需要、且你同意改变所有者的单个目录执行；先非递归试
takeown /f "<单个目录>" /d y
icacls "<单个目录>" /grant "$($env:USERNAME):(OI)(CI)R" /C
```

> `takeown` 会改变所有者，属于不可逆的权限变更；只在你明确同意时按目录执行，不做 `*.tmp /r` 批量。

### 1.3 可读性验证与内容盘点

```powershell
$failed = @()
Get-Content ".tmp\acl_dirs_$Stamp.txt" | ForEach-Object {
  try { Get-ChildItem -LiteralPath $_ -Force -ErrorAction Stop | Out-Null }
  catch { $failed += $_ }
}
"readable=$((Get-Content ".tmp\acl_dirs_$Stamp.txt").Count - $failed.Count)  failed=$($failed.Count)"
$failed | Set-Content ".tmp\acl_still_denied_$Stamp.txt" -Encoding UTF8
```

盘点文件数与字节（仍只读）：

```powershell
@'
import json, sys
from pathlib import Path
dirs = [Path(x.strip()) for x in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if x.strip()]
rows = []
for d in dirs:
    files = total = 0
    try:
        for p in d.rglob("*"):
            if p.is_file():
                files += 1
                total += p.stat().st_size
        rows.append({"path": str(d), "files": files, "bytes": total, "readable": True})
    except OSError as exc:
        rows.append({"path": str(d), "error": str(exc), "readable": False})
print(json.dumps(rows, ensure_ascii=False, indent=1))
'@ | Set-Content ".tmp\acl_inventory_$Stamp.py" -Encoding UTF8
python ".tmp\acl_inventory_$Stamp.py" ".tmp\acl_dirs_$Stamp.txt" |
  Out-File ".tmp\acl_inventory_$Stamp.json" -Encoding UTF8
```

### 1.4 重新发现并判定去留

```powershell
python tools\cleanup_test_artifacts.py --discover `
  --json-out ".tmp\acl_after_$Stamp.json"

$After = ".tmp\acl_after_$Stamp.json"
python -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));print({t:(len(d['tiers'][t]),sum(r['size_bytes'] for r in d['tiers'][t])) for t in ('T1','T2','T3')})" $After
```

判定规则：

- 变成 **T2**（可分类的过期临时物）→ 才可进入自动清单，走 1.5。
- 仍是 **T3**（归属不明/近期/其他未知）→ **不能自动删除**；在 `.tmp\acl_decision_$Stamp.md` 记录“保留/人工处置/后续规则调整”，不要绕过清单直接删。
- 若打算把某类 T3 纳入自动清理，需要改发现规则并单独走代码包，不在本次清单内。


### 1.5 冻结清单 → 人工批准 → 执行（仅 T1/T2）

```powershell
python tools\cleanup_test_artifacts.py --discover `
  --manifest-out ".tmp\cleanup_manifest_$Stamp.json" `
  --mode recycle

# 读取清单 sha256 与候选，人工核对（逐项看 relpath / bytes / reason）
$m = Get-Content ".tmp\cleanup_manifest_$Stamp.json" -Raw -Encoding UTF8 | ConvertFrom-Json
"manifest_sha256=$($m.manifest_sha256)  candidates=$($m.candidates.Count)  unfrozen=$($m.unfrozen.Count)"
$m.candidates | Select-Object id,relpath,tier,size_bytes,files,reason | Format-Table -AutoSize
```

**人工批准后**才执行（`--mode` 必须与清单 `action` 一致；旧清单会被拒收）：

```powershell
python tools\cleanup_test_artifacts.py --apply `
  --manifest ".tmp\cleanup_manifest_$Stamp.json" `
  --expect-sha256 "<上一步的 manifest_sha256>" `
  --mode recycle `
  --receipt-out ".tmp\cleanup_receipt_$Stamp.json"

# 复核
$r = Get-Content ".tmp\cleanup_receipt_$Stamp.json" -Raw -Encoding UTF8 | ConvertFrom-Json
"status=$($r.status) removed=$($r.removed) failed=$($r.failed.Count) protection_ok=$($r.protection_verify.ok)"
```

完成判据：`status=completed`、`failed=[]`、`protection_verify.ok=true`；否则停止并保留回执。

### 1.6 收尾核验

```powershell
python tools\workspace_size_audit.py gates --no-write --json | Out-File ".tmp\gates_after_acl_$Stamp.json" -Encoding UTF8
python tools\workspace_size_audit.py hygiene --json | Out-File ".tmp\hygiene_after_acl_$Stamp.json" -Encoding UTF8
$Gates = ".tmp\gates_after_acl_$Stamp.json"
python -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8-sig'));print([(c['id'],c['ok'],c.get('count')) for c in d['thresholds']['checks']])" $Gates
```

回滚：回收站恢复由你在资源管理器确认；`.tmp\cleanup_receipt_$Stamp.json` 是逐项台账。**不要清空回收站**直到确认无回滚需求。

---

## 2. 场景/道具画风迁移（逐图声明）

> 这一步会**写正式资产库** `$GlobalDir\scenes_bank\scenes_bank.json` / `props_bank\props_bank.json`，属正式产物变更；先备份，再声明，再验证。

### 2.1 备份

```powershell
$Backup = ".tmp\asset_migration_$Stamp"
New-Item -ItemType Directory -Force $Backup | Out-Null
Copy-Item "$GlobalDir\scenes_bank\scenes_bank.json" "$Backup\scenes_bank.json"
Copy-Item "$GlobalDir\props_bank\props_bank.json"   "$Backup\props_bank.json"
Get-FileHash "$Backup\scenes_bank.json","$Backup\props_bank.json" -Algorithm SHA256 |
  Format-Table Path,Hash -AutoSize | Out-File "$Backup\sha256.txt" -Encoding UTF8
```

### 2.2 重新扫描候选（只读）

```powershell
$env:VIDEO_STYLE = "gufeng"
python tools\migrate_asset_style.py --scan-scene-prop `
  --global-dir $GlobalDir `
  --target-style gufeng `
  --out ".tmp\scene_prop_scan_$Stamp.json" `
  --json
```

当前预期候选（以本次扫描为准）：

| 类型 | identifier | 待声明视图 |
|---|---|---|
| 场景 | `照月湾荷塘` | wide / near / side |
| 道具 | `油纸伞` | image |
| 道具 | `酒壶` | image |
| 道具 | `钓杆` | image |

### 2.3 填写逐图声明（绑定路径与 SHA-256）

先取得候选图片的实际路径与摘要，**对人看过的那张图**取值：

```powershell
Get-ChildItem "$GlobalDir\scenes_bank\照月湾荷塘" -Filter *.png |
  Get-FileHash -Algorithm SHA256 | Format-Table Path,Hash -AutoSize
Get-ChildItem "$GlobalDir\props_bank\油纸伞","$GlobalDir\props_bank\酒壶","$GlobalDir\props_bank\钓杆" -Filter *.png -ErrorAction SilentlyContinue |
  Get-FileHash -Algorithm SHA256 | Format-Table Path,Hash -AutoSize
```

把模板存成 `.tmp\scene_prop_declaration_$Stamp.json`。`stamp` 必须同时给 `path` 与
`sha256`，脚本写入前会重新计算摘要，不匹配即拒写；`skip` 不需要路径。只声明你
确认可用的图，未确认的保持 `skip`（后续重新生成，不会被当成当前画风消费）。

```json
{
  "schema": "scene_prop_style_declaration/1",
  "target_style": "gufeng",
  "operator": "填写你的名字",
  "basis": "人工逐图复核旧图来源与画风可用性",
  "assets": [
    {
      "kind": "scene",
      "identifier": "照月湾荷塘",
      "images": {
        "wide": {
          "action": "stamp",
          "path": "C:\\myFloders\\git\\aiVideo\\output\\锦衣夜行\\global\\scenes_bank\\照月湾荷塘\\wide.png",
          "sha256": "<用 Get-FileHash 得到的 64 位摘要>",
          "basis": "复核为古风真人可用"
        },
        "near": {"action": "skip", "basis": "未确认/需重生成"},
        "side": {"action": "skip", "basis": "未确认/需重生成"}
      }
    },
    {
      "kind": "prop",
      "identifier": "油纸伞",
      "images": {
        "image": {
          "action": "stamp",
          "path": "C:\\myFloders\\git\\aiVideo\\output\\锦衣夜行\\global\\props_bank\\油纸伞\\prop.png",
          "sha256": "<用 Get-FileHash 得到的 64 位摘要>",
          "basis": "复核为古风真人可用"
        }
      }
    }
  ]
}
```

### 2.4 应用声明（校验路径/摘要、备份、原子写）

把脚本存成 `.tmp\apply_scene_prop_declaration_$Stamp.py` 后执行 `--dry-run` 预览，再正式执行：

```python
import argparse, hashlib, json, os, re, shutil
from pathlib import Path

CONTRACT_VERSION = 2


def prefix(view: str) -> str:
    return view if view == "image" else f"{view}_image"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def declared_path(raw: str, root: Path) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    try:
        p.relative_to(root)
    except ValueError:
        raise SystemExit(f"声明路径不在 global 目录内: {p}")
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--global-dir", required=True)
    ap.add_argument("--declaration", required=True)
    ap.add_argument("--backup-dir", required=True)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    root = Path(args.global_dir).resolve()
    decl = json.loads(Path(args.declaration).read_text(encoding="utf-8"))
    target = str(decl.get("target_style") or "").strip()
    operator = str(decl.get("operator") or "").strip()
    if not target or not operator:
        raise SystemExit("declaration 必须提供 target_style 与 operator")

    banks = {
        "scene": (root / "scenes_bank" / "scenes_bank.json", "scenes"),
        "prop": (root / "props_bank" / "props_bank.json", "props"),
    }
    payloads = {}
    for kind, (path, key) in banks.items():
        if not path.is_file():
            raise SystemExit(f"缺少 {path}")
        payloads[kind] = (path, key, json.loads(path.read_text(encoding="utf-8")))

    changes = []
    for asset in decl.get("assets") or []:
        kind = str(asset.get("kind") or "")
        ident = str(asset.get("identifier") or "")
        if kind not in payloads or not ident:
            raise SystemExit(f"非法资产声明: {asset!r}")
        _path, key, data = payloads[kind]
        entry = (data.get(key) or {}).get(ident)
        if not isinstance(entry, dict):
            raise SystemExit(f"{kind} {ident} 不存在")
        for view, spec in (asset.get("images") or {}).items():
            spec = spec or {}
            action = str(spec.get("action") or "")
            if action == "skip":
                continue
            if action != "stamp":
                raise SystemExit(f"{kind} {ident} {view}: action 只能是 stamp/skip")
            raw_path = str(spec.get("path") or "").strip()
            expected = str(spec.get("sha256") or "").strip().lower()
            if not raw_path or not expected:
                raise SystemExit(f"{kind} {ident} {view}: stamp 必须提供 path 与 sha256")
            if not re.fullmatch(r"[0-9a-f]{64}", expected):
                raise SystemExit(f"{kind} {ident} {view}: sha256 必须是 64 位十六进制")
            image_path = declared_path(raw_path, root)
            if not image_path.is_file():
                raise SystemExit(f"图片不存在: {image_path}")
            actual = sha256_file(image_path)
            if actual != expected:
                raise SystemExit(
                    f"图片摘要不匹配: {image_path} 期望 {expected} 实际 {actual}")
            p = prefix(view)
            entry[p] = str(image_path)
            entry[f"{p}_sha256"] = actual
            entry[f"{p}_video_style"] = target
            entry[f"{p}_asset_contract_version"] = CONTRACT_VERSION
            entry[f"{p}_style_source"] = "explicit_migration"
            entry[f"{p}_style_declared_by"] = operator
            entry[f"{p}_style_basis"] = str(spec.get("basis") or decl.get("basis") or "")
            changes.append(f"{kind}:{ident}:{view}")

    print("planned:", json.dumps(changes, ensure_ascii=False))
    if args.dry_run:
        return 0

    backup = Path(args.backup_dir)
    backup.mkdir(parents=True, exist_ok=True)
    for kind, (path, _key, data) in payloads.items():
        shutil.copy2(path, backup / path.name)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    print(f"stamped {len(changes)} image(s); backup={backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

执行：

```powershell
$Decl  = ".tmp\scene_prop_declaration_$Stamp.json"
$Apply = ".tmp\apply_scene_prop_declaration_$Stamp.py"

# 1) 预览：校验路径/摘要，不写任何文件
python $Apply --global-dir $GlobalDir --declaration $Decl `
  --backup-dir ".tmp\asset_migration_$Stamp\pre_apply" --dry-run

# 2) 正式写（会先复制 JSON 到 backup-dir）
python $Apply --global-dir $GlobalDir --declaration $Decl `
  --backup-dir ".tmp\asset_migration_$Stamp\pre_apply"
```

> 脚本只改元数据与 `*_image` 路径，不动图片文件；`*_image_sha256` 记录人工核对的
> 那张图，后续若图片被替换，摘要字段可用于追查。重写 JSON 会统一缩进，原格式以
> 备份为准。

### 2.5 验证

```powershell
python tools\migrate_asset_style.py --scan-scene-prop `
  --global-dir $GlobalDir --target-style gufeng `
  --out ".tmp\scene_prop_scan_after_$Stamp.json" --json

$AfterScan = ".tmp\scene_prop_scan_after_$Stamp.json"
python -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));print(json.dumps(d['summary'],ensure_ascii=False))" $AfterScan
```

再用消费端判据确认：

```powershell
python -c "import json;from shared.assets_bank import SceneAssetsBank,PropAssetsBank;sb=SceneAssetsBank(r'$GlobalDir\scenes_bank');sb.load(read_only=True);pb=PropAssetsBank(r'$GlobalDir\props_bank');pb.load(read_only=True);print([(s,sb.resolve_scene(s)['ok'],sb.resolve_scene(s)['reason']) for s in ['照月湾荷塘']]);print([(p,pb.resolve_prop(p)['ok'],pb.resolve_prop(p)['reason']) for p in ['油纸伞','酒壶','钓杆']])"
```

期望：已 stamp 的资产 `ok=True`；`skip` 的仍 `legacy_unstamped`（计划里仍会重新生成，属预期）。

再核对登记的路径与人工看的图一致：

```powershell
python -c "import json,sys;d=json.load(open(sys.argv[1],encoding='utf-8'));e=d['scenes']['照月湾荷塘'];print(e.get('wide_image'));print(e.get('wide_image_sha256'))" "$GlobalDir\scenes_bank\scenes_bank.json"
```

### 2.6 回滚

```powershell
Copy-Item ".tmp\asset_migration_$Stamp\pre_apply\scenes_bank.json" "$GlobalDir\scenes_bank\scenes_bank.json" -Force
Copy-Item ".tmp\asset_migration_$Stamp\pre_apply\props_bank.json"   "$GlobalDir\props_bank\props_bank.json" -Force
# 再用 2.5 的扫描确认回到 pending
```

---

## 3. 统一完成判据

```powershell
python tools\ruff_gate.py
if ($LASTEXITCODE -ne 0) { throw "ruff_gate 未通过" }

python tools\workspace_size_audit.py hygiene --json |
  Out-File ".tmp\hygiene_final_$Stamp.json" -Encoding UTF8
python -c "import json,sys;print('hygiene_ok=',json.load(open(sys.argv[1],encoding='utf-8'))['ok'])" ".tmp\hygiene_final_$Stamp.json"

python tools\print_effective_config.py --stage all --check
if ($LASTEXITCODE -ne 0) { throw "config --check 未通过" }

python -c "from step01_script_gen.quality_issues import RULE_SOURCE_FINGERPRINT as f;print('RULE=',f)"
```

- `ruff_gate` rc=0、`hygiene` ok、`--check` 0 问题、`RULE_SOURCE_FINGERPRINT=4fba3d45a6851f41`。
- 清理：`receipt.status=completed` 且 `protection_verify.ok=true`（仅在你批准并执行时）。
- 迁移：扫描 summary 中目标资产的 `state` 从 `pending` 变为 `ok`（或按声明保持 `skip`）。
- 记录：在 `.tmp\/acl_decision_$Stamp.md` 与 `.tmp\/asset_migration_$Stamp\/` 保留清单、回执、备份与扫描报告。
