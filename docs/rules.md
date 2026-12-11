# 自定义转换规则（进阶）

VRMify 内置了覆盖主流 MMD / 二游官模与社区模型命名习惯的默认规则（[convert/rules/default.json](../convert/rules/default.json)），绝大多数模型直接转换即可，**不需要写任何规则文件**。

当你有一批使用特殊命名规范的模型，或者希望批量统一调整骨骼映射、表情词典、材质裁剪、7 类物理手感与护栏阈值时，可以通过纯 JSON 规则文件做**增量覆盖**。

---

## 一、如何打开与使用

### 图形界面
1. **设置页入口**：在左侧「转换」设置页常规选项底部（「保存到」下方、「高级设置」上方），点击 **「转换规则 → 管理…」** 直接打开规则管理弹窗（切到「仅转 PMX」时自动隐藏）；
2. **快捷键**：在主窗口按 **`Alt+Shift+R`** 也可随时呼出弹窗；
3. **顶栏激活提醒**：放入任意自定义 `.json` 规则（或使用 `--rules-ui` 启动）后，顶栏会自动显示 **`规则 [N]`** 角标提醒当前启用了自定义规则，点一下即可快切。

弹窗内可执行四件事：
- **导入规则…**：支持一次多选本地 `.json`（或 `.json.disabled`）文件，自动校验合法性后写入 `rules/` 目录并立即启用；格式有误时会给出具体报错且不落盘；
- **打开规则目录**：自动创建目录并生成参考模板 `example.json.disabled`（改名为 `.json` 或导入即生效）；
- **自由勾选组合**：每份 `.json` 都有独立复选框，可同时勾选多份按文件名升序叠加组合，取消勾选即临时停用（记录于 `settings.json` 黑名单，不删除原文件）；
- **重新加载 / 刷新预览**：手动编辑 JSON 后点击「重新加载」和「↻ 刷新预览」，无需重启即可实时对比新组合下的 3D 预览效果。

规则目录默认位置：
- **Windows 便携版**：程序目录下的 `rules/`（目录不可写时回退到 `%APPDATA%\VRMify\rules\`）；
- **macOS `.app`**：`~/Library/Application Support/VRMify/rules/`；
- **Linux**：程序目录下的 `rules/`（不可写时回退到 `$XDG_DATA_HOME/VRMify/rules/` 或 `~/.local/share/VRMify/rules/`）；
- 设置环境变量 `VRMIFY_DATA` 时落在 `<VRMIFY_DATA>/rules/`。

### 命令行
```bash
# 加载单个规则文件或整个规则目录（可多次指定，按顺序叠加在内置默认规则之上）
python convert/pmx2vrm.py "model.pmx" -o "model.vrm" --rules my_rules.json
python convert/pmx2vrm.py "model.pmx" -o "model.vrm" --rules ./my_rules_dir/
```

---

## 二、加载顺序、合并语义与容错

1. **三层叠加顺序**：`convert/rules/default.json`（内置只读基线）→ 规则目录 `*.json`（按文件名升序，跳过已停用项）→ CLI `--rules` / Python API `rules=`。
2. **增量合并语义**（只需写你想改动的键，**不要复制整份 `default.json`**）：
   - **开放词典**（骨名映射、表情预设映射、`combos`、`physics.classify`、`physics.autophys`）：递归合并；将某个键设为 `null` 表示**删除**内置条目。
   - **定型结构体可空开关**（`materials.outline_width_mm`、`physics.policies.<类别>.omega_max` 及 `physics.guards` 中允许关闭的护栏阈值）：设为 `null` 表示**显式关闭/沿用模型原值**，不会回退到默认非空值。
   - **列表**：直接写 JSON 数组表示**整表替换**；写 `{"prepend": [...], "append": [...], "remove": [...]}` 表示**增量编辑**（其中 `prepend` 会把已存在的同值条目提升到最前面）。
3. **参数优先级**：命令行显式传入的 `--spring-gravity`、`--spring-gravity-skirt` 优先覆盖规则里的重力；`--spring-stiffness`（及界面硬度滑块）作为整体倍率叠乘在规则结果之上。
4. **单文件容错**：某份 `.json` 存在语法错误、非法正则、未知字段或越界数值时，会记一条警告并跳过该文件，不中断转换主流程；弹窗里会直接显示具体错误原因。

---

## 三、条件指纹 `when`（可选）

顶层 `"when"` 默认为 `null`（对所有模型生效）。如果某套规则只适用于特定内部结构的模型，可声明条件指纹（多个条件同时满足 AND，正则忽略大小写）：

| 字段 | 类型 | 匹配目标 |
| :--- | :--- | :--- |
| `bone_re` | 正则字符串 | 任意骨骼的日文名 / 英文名 |
| `mat_re` | 正则字符串 | 任意材质的日文名 / 英文名 |
| `morph_re` | 正则字符串 | 任意表情的日文名 / 英文名 |
| `comment_re` | 正则字符串 | 模型备注（`comment` / `comment_en`） |
| `name_re` | 正则字符串 | 模型内部名（`name` / `name_en`） |
| `mat_all` | 字符串列表 | 模型中必须**同时存在**列表内所有材质名（不区分大小写精确匹配 `name` / `name_en`） |
| `bone_all` | 字符串列表 | 模型中必须**同时存在**列表内所有骨名（不区分大小写精确匹配 `name` / `name_en`） |
| `file_re` | 正则字符串 | 输入模型文件名（basename，忽略大小写；仅靠文件名区分多版本皮肤时使用） |

优先推荐使用 `mat_all` / `bone_all` / `*_re` 按模型内部结构判定，不受路径与重命名影响；仅在同一模型存在多份同名骨架皮肤时配合 `file_re` 细化区分。

---

## 四、四个可配置区块速查

完整基线键值请直接参考 [convert/rules/default.json](../convert/rules/default.json)。

### 1. `bones`（骨骼映射与非人形骨改挂）
- `mmd_to_vrm`：PMX 主骨名 → VRM humanoid 槽位字典；
- `alt_to_vrm`：PMX 英文名（`name_en`）兜底映射字典；
- `en_prefixes`：英文骨名前缀剥离正则列表（如 `mixamorig:`、`bip0*1`）；
- `en_bones` / `en_limbs` / `en_fingers`：英文骨架词根映射字典；
- `reparent`（列表，支持增量补丁）：调整**非人形**辅助骨/配饰骨的父骨骼，在 T-pose 之前执行（配饰会随之正确转入 T-pose）；内置自动保护所有 humanoid 骨及其祖先，且自动防环。每条支持：
  - `match`（必填正则，匹配骨名 `name` / `name_en`）、`exclude`（可选排除正则）、`to`（必填，目标 humanoid 槽位名如 `"leftLowerArm"` 或模型内精确骨名）。

### 2. `expressions`（表情预设、组合与高光）
- `preset_1_0` / `preset_0_x` / `preset_cn`：日/中标准表情名 → 预设名映射；
- `combos`：仅支持 5 个情绪预设（`happy`、`angry`、`sad`、`relaxed`、`surprised`），每个预设下按具名面板 `brow` / `eye` / `mouth` 配置候选列表 `[表情名或双侧名列表, 权重]`（权重范围 `0～2`，`"@en"` 代表该部位的英文自动匹配）；
- `extras`：
  - `hide_highlight_morph_re` / `hide_highlight_mat_re` / `hide_highlight_hi_re` / `hide_highlight_eye_re` / `hide_highlight_not_re`：眼睛高光识别与排除正则；
  - `hide_highlight_exact_mats`：精确命中的高光材质名列表（不区分大小写，如 `["hi", "hi+", "eyes+"]`）；
  - `tongue`：吐舌表情候选名列表。

### 3. `materials`（材质开关与逐材质覆写）
- `prune_dead_alpha0`（布尔，默认 `true`）：跳过初始 `alpha < 0.01` 且无材质表情可将其显示的死隐藏材质；
- `ignore_global_alpha_morph`（布尔，默认 `true`）：判定透明模式时忽略作用于全体材质（`mat_idx = -1`）的全局淡出表情；
- `outline_width_mm`（`null` 或 `0.0～3.0`，默认 `null`）：全局覆盖描边线宽（单位 mm；`null` 沿用 PMX 材质自带 `edge_size`）；
- `outline_skip_transparent`（布尔，默认 `false`）：对非不透明材质（`BLEND` / `MASK`）跳过描边，避免睫毛/腮红/玻璃外围出现黑边；
- `overrides`（列表，支持增量补丁）：按顺序匹配的逐材质覆写规则（后命中项覆盖先命中项的同名字段），同时作用于 VRM 1.0 与 VRM 0.x：
  - `match`（必填正则，匹配材质 `name` / `name_en`）、`exclude`（可选排除正则）；
  - `double_sided`（布尔，显式设定后不会被 `double_walled_blend` 自动改回）；
  - `alpha_mode`（`"OPAQUE"` / `"MASK"` / `"BLEND"`）；
  - `outline`（布尔，可按材质单独强制开/关描边）、`outline_width_mm`（`0.0～3.0`）、`outline_color`（`[r, g, b]`，每通道 `0～1` sRGB）；
  - `shade_shift`（`-1.0～1.0`）、`shade_toony`（`0.0～1.0`）、`shade_scale`（`0.0～1.0`，按 `diffuse × shade_scale` 直接设定阴影色，适合柔化面部阴影）。

### 4. `physics`（7 类物理策略、护栏与自动补物理）
- `classify`：6 条分类正则（匹配前自动做 NFKC 归一化）：`bust`、`soft_tissue`、`tail_cape`、`ribbon`、`skirt`、`sleeve`；
- `policies`：7 个物理类别（`hair`、`bust`、`skirt`、`ribbon`、`tail_cape`、`arm`、`leg`），每类包含：
  - `omega`（每帧回正角速度）、`drag`（阻尼 `0～0.999`）、`gravity`（重力）、`seg_min`（抽稀最小节长 m）、`hit_min` / `hit_max`（碰撞半径上下限 m）、`min_len`（最小链长 m）、`stiff_min` / `stiff_max`（硬度上下限）、`omega_max`（短节最大角速度，可设 `null` 关闭）、`collide`（是否参与碰撞）；
- `guards`（底层护栏与碰撞开关）：
  - `max_osc_hz`（默认 `8.0`，范围 `0.5～14.5`，`null` 关闭）：60 fps 下基于球面归一化方程的自由振荡频率上限；
  - `hit_len_ratio`（默认 `0.72`，`null` 关闭）：单节碰撞球半径不超过 `节长 × ratio`；
  - `short_skirt_len`（默认 `0.10`，`null` 关闭）及配套目标值 `short_skirt_omega`（`0.60`）、`short_skirt_drag`（`0.75`）、`short_skirt_omega_max`（`0.90` / `null`）、`short_skirt_hit_ratio`（`0.50` / `null`）：小于该长度的短裙饰自动柔化缩球；
  - `gravity_rest_budget`（默认 `0.015` m，`null` 关闭）：单链理论静止下坠预算，自动限幅斜伸长链重力；
  - `bust_max_len`（`0.18` m）、`bust_max_bones`（`3`）：胸骨几何门控上限；
  - `narrow_joint_deg`（`10.0`° / `null`）、`narrow_joint_max_bones`（`2`）、`narrow_joint_drag`（`0.80`）：PMX 窄限位短半刚性饰品高阻尼保护；
  - `long_chain_joints`（`10` / `null`）、`long_chain_drag`（`0.72`）：超长链中下段阻尼补偿；
  - `shrink_leg_col_kinds`（默认 `["skirt", "ribbon", "tail_cape"]`）：静止重叠时缩小大腿碰撞体的类别列表；
  - `prune_unreachable_colliders`（`true`）：跨区不可达碰撞体保守裁剪；
  - `hair_arm_collide`（`true`）、`shrink_leg_col`（`true`）、`leg_proxy`（`true`）、`leg_proxy_max`（`1.0`）：全局碰撞行为开关。
- `chain_overrides`（列表，支持增量补丁）：按顺序匹配的逐链物理覆写（逐骨比对链内骨的 `name` / `name_en`），精准处理个别特殊物理链而不干扰全局 7 类策略，同时兼容 VRM 1.0 与 VRM 0.x：
  - `match`（必填正则）、`exclude`（可选排除正则）；
  - `enabled`（布尔，设为 `false` 时跳过该链，保持刚性随父骨运动）；
  - `kind`（7 类之一：`hair` / `bust` / `skirt` / `ribbon` / `tail_cape` / `arm` / `leg`，强制覆盖自动分类）；
  - `pin_roots`（整数 `0～8`，固定链首前 `N` 节为刚性，从第 `N` 节起做物理）；
  - `center`（字符串：`"root"` 根节点、`"parent"` 链首直接父骨、任意 humanoid 槽位名或模型内精确骨名；自动校验为链首祖先节点，不满足时记警告并忽略）；
  - `exclude_collider_roles`（列表，元素取自 `head` / `torso` / `arm` / `hand` / `leg` / `foot`，屏蔽指定部位碰撞体）；
  - `collide`（布尔）、`omega`、`drag`、`gravity`、`hit_max`（覆盖该链的策略参数，仍受 Guard 1/2/3 稳定性护栏保护）。
- `autophys`：无刚体模型自动补物理的 5 条正则（`swing_re`、`never_re`、`face_re`、`hair_re`、`skirt_re`）。

---

## 五、常用示例

### 示例 1：补充自定义表情候选与高光材质名
```json
{
  "version": 1,
  "name": "自定义表情与高光",
  "expressions": {
    "preset_1_0": {
      "特殊眨眼": "blink"
    },
    "combos": {
      "sad": {
        "eye": {
          "prepend": [["哭眼A", 0.7]]
        }
      }
    },
    "extras": {
      "hide_highlight_exact_mats": {
        "append": ["eye_sparkle"]
      }
    }
  }
}
```

### 示例 2：微调物理手感，并关闭某条护栏
```json
{
  "version": 1,
  "name": "更飘逸的头发与飘带",
  "physics": {
    "policies": {
      "hair": { "drag": 0.58, "stiff_min": 1.1 },
      "ribbon": { "drag": 0.58, "gravity": 0.0 }
    },
    "guards": {
      "gravity_rest_budget": null,
      "hair_arm_collide": false
    }
  }
}
```

### 示例 3：仅对特定骨架特征生效（条件指纹）
```json
{
  "version": 1,
  "name": "保留特定系列的隐藏换装材质",
  "when": {
    "bone_re": "^MyStudio_Root$",
    "mat_re": "Outfit_Hide"
  },
  "materials": {
    "prune_dead_alpha0": false
  }
}
```

### 示例 4：单模型定向修复（多条件指纹 + 改挂 + 逐材质 + 逐链物理）
```json
{
  "version": 1,
  "name": "单模型定向修复模板",
  "when": {
    "mat_all": ["Face", "FrontHair"],
    "bone_all": ["左袖_01", "前裙_01"],
    "file_re": "^MyChar_.*\\.pmx$"
  },
  "bones": {
    "reparent": [
      { "match": "^袖章_", "to": "leftLowerArm" }
    ]
  },
  "materials": {
    "outline_skip_transparent": true,
    "overrides": [
      {
        "match": "^Face$",
        "double_sided": false,
        "shade_shift": 0.15,
        "shade_toony": 0.15,
        "shade_scale": 0.96
      },
      {
        "match": "Hair$",
        "outline_width_mm": 0.35
      }
    ]
  },
  "physics": {
    "chain_overrides": [
      {
        "match": "^[左右]袖_",
        "pin_roots": 1,
        "center": "parent"
      },
      {
        "match": "^Coat_",
        "exclude_collider_roles": ["arm", "hand"],
        "drag": 0.72
      },
      {
        "match": "^前裙_",
        "kind": "skirt",
        "omega": 0.75,
        "gravity": 0.06
      }
    ]
  }
}
```
