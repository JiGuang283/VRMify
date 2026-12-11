# -*- coding: utf-8 -*-
"""可配置转换规则引擎（纯 JSON、零外部依赖）。

三层加载顺序：
  1. 内置基础规则：convert/rules/default.json（随 PyInstaller 打包，只读）
  2. 用户规则目录：<DATA_DIR>/rules/*.json（按文件名排序叠在内置之上；可用 disabled 黑名单停用）
  3. 显式传入规则：CLI --rules <文件或目录> 或 Python API 参数

合并语义（增量补丁）：
  * 开放词典（骨名映射、表情映射、combos、classify、autophys 等）：递归合并；值为 None（JSON null）时删除对应键
  * 定型结构体可空字段（materials.outline_width_mm、physics.policies.*.omega_max 与 physics.guards 可空护栏）：值为 None 时显式保留 None 以关闭该项
  * list：直接写数组表示整表替换；写 {"append": [...], "prepend": [...], "remove": [...]} 做增量编辑（prepend 会把已有项提到最前）

条件指纹（when，可选）：
  * 顶层 "when": {"bone_re", "mat_re", "morph_re", "comment_re", "name_re", "file_re", "mat_all", "bone_all"}
  * 默认 null（始终生效）；设置后在 pmx2vrm.convert() 读完 model 时按模型内部结构（及可选文件名）匹配（全部条件 AND）。

跨多进程：
  * 仅传递纯 JSON 可序列化的 spec dict（{"dir": ..., "disabled": [...], "extra": [...]}）给子进程，
    子进程内按需加载并编译正则，避免 pickle 已编译对象。
"""
import copy
import functools
import hashlib
import json
import os
import re
import sys


SUPPORTED_VERSION = 1
TOP_KEYS = frozenset({"version", "name", "description", "when", "bones", "expressions", "materials", "physics"})
META_KEYS = frozenset({"version", "name", "description", "when"})
SECTION_KEYS = ("bones", "expressions", "materials", "physics")
WHEN_RE_KEYS = frozenset({"bone_re", "mat_re", "morph_re", "comment_re", "name_re", "file_re"})
WHEN_ALL_KEYS = frozenset({"mat_all", "bone_all"})
WHEN_KEYS = WHEN_RE_KEYS | WHEN_ALL_KEYS
BONE_MAP_KEYS = frozenset({"mmd_to_vrm", "alt_to_vrm", "en_bones", "en_limbs", "en_fingers"})
BONE_KEYS = BONE_MAP_KEYS | {"en_prefixes", "reparent"}
_REPARENT_KEYS = frozenset({"match", "exclude", "to"})
EXPR_MAP_KEYS = frozenset({"preset_1_0", "preset_0_x", "preset_cn"})
EXPR_KEYS = EXPR_MAP_KEYS | {"combos", "extras"}
COMBO_PRESETS = frozenset({"happy", "angry", "sad", "relaxed", "surprised"})
EXPR_EXTRA_RE_KEYS = frozenset({
    "hide_highlight_morph_re", "hide_highlight_mat_re",
    "hide_highlight_hi_re", "hide_highlight_eye_re", "hide_highlight_not_re",
})
EXPR_EXTRA_LIST_KEYS = frozenset({"hide_highlight_exact_mats", "tongue"})
EXPR_EXTRA_KEYS = EXPR_EXTRA_RE_KEYS | EXPR_EXTRA_LIST_KEYS
MAT_BOOL_KEYS = frozenset({"prune_dead_alpha0", "ignore_global_alpha_morph", "outline_skip_transparent"})
MAT_KEYS = MAT_BOOL_KEYS | {"outline_width_mm", "overrides"}
_MAT_ALPHA_MODES = frozenset({"OPAQUE", "MASK", "BLEND"})
_MAT_OV_KEYS = frozenset({
    "match", "exclude", "double_sided", "alpha_mode",
    "outline", "outline_width_mm", "outline_color",
    "shade_shift", "shade_toony", "shade_scale",
})
PHYS_KEYS = frozenset({"classify", "policies", "guards", "autophys", "chain_overrides"})
CLASSIFY_KEYS = frozenset({"bust", "soft_tissue", "tail_cape", "ribbon", "skirt", "sleeve"})
POLICY_KINDS = frozenset({"hair", "bust", "skirt", "ribbon", "tail_cape", "arm", "leg"})
_COLLIDER_ROLE_BUCKETS = frozenset({"head", "torso", "arm", "hand", "leg", "foot"})
_CHAIN_OV_NUM_KEYS = ("omega", "drag", "gravity", "hit_max")
_CHAIN_OV_KEYS = frozenset({
    "match", "exclude", "enabled", "kind", "pin_roots", "center",
    "exclude_collider_roles", "collide", "omega", "drag", "gravity", "hit_max",
})
AUTOPHYS_KEYS = frozenset({"swing_re", "never_re", "face_re", "hair_re", "skirt_re"})
PANEL_NUM = {"brow": 1, "eye": 2, "mouth": 3, "1": 1, "2": 2, "3": 3}

_POLICY_NUM_RANGES = {
    "omega": (0.0, 20.0, False),          # (lo, hi, allow_none)
    "drag": (0.0, 0.999, False),
    "gravity": (0.0, 5.0, False),
    "seg_min": (0.001, 2.0, False),
    "hit_min": (0.0, 1.0, False),
    "hit_max": (0.001, 1.0, False),
    "min_len": (0.0, 2.0, False),
    "stiff_min": (0.0, 50.0, False),
    "stiff_max": (0.01, 100.0, False),
    "omega_max": (0.05, 20.0, True),
}
_POLICY_KEYS = frozenset(_POLICY_NUM_RANGES) | {"collide"}

_GUARD_NUM_RANGES = {
    # 60fps 归一化 Verlet 方程的振荡频率渐近线为 15 Hz（cos(2πf/60)=0），合法上限取 14.5 Hz
    "max_osc_hz": (0.5, 14.5, True, False),              # (lo, hi, allow_none, must_int)
    "hit_len_ratio": (0.1, 2.0, True, False),
    "short_skirt_len": (0.0, 0.5, True, False),
    "short_skirt_omega": (0.0, 20.0, False, False),
    "short_skirt_drag": (0.0, 0.999, False, False),
    "short_skirt_omega_max": (0.05, 20.0, True, False),
    "short_skirt_hit_ratio": (0.1, 2.0, True, False),
    "gravity_rest_budget": (0.0, 0.5, True, False),
    "bust_max_len": (0.01, 1.0, False, False),
    "bust_max_bones": (1, 20, False, True),
    "narrow_joint_deg": (0.0, 90.0, True, False),
    "narrow_joint_max_bones": (1, 20, False, True),
    "narrow_joint_drag": (0.0, 0.999, False, False),
    "long_chain_joints": (2, 100, True, True),
    "long_chain_drag": (0.0, 0.999, False, False),
    "leg_proxy_max": (0.0, 5.0, False, False),
}
_GUARD_BOOL_KEYS = frozenset({
    "prune_unreachable_colliders", "hair_arm_collide", "shrink_leg_col", "leg_proxy",
})
_GUARD_KEYS = frozenset(_GUARD_NUM_RANGES) | _GUARD_BOOL_KEYS | {"shrink_leg_col_kinds"}
_NULLABLE_GUARD_KEYS = frozenset(k for k, (_, _, allow_none, _) in _GUARD_NUM_RANGES.items() if allow_none)

EXAMPLE_FILENAME = "example.json.disabled"
EXAMPLE_CONTENT = """{
  "version": 1,
  "name": "自定义规则示例（改名为 .json 即生效）",
  "description": "本文件以 .disabled 结尾默认不生效；复制并改名为 my_rules.json 后在规则管理中点击「重新加载」即可生效。",
  "when": null,
  "expressions": {
    "combos": {
      "sad": {
        "eye": {
          "prepend": [["示例哭眼", 0.6]]
        }
      }
    },
    "extras": {
      "hide_highlight_exact_mats": {
        "append": ["my_eye_hi"]
      }
    }
  },
  "physics": {
    "policies": {
      "hair": {
        "drag": 0.65
      }
    }
  }
}
"""


def default_path():
    """内置 default.json 的磁盘路径（兼容源码运行与 PyInstaller 打包）。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = os.path.join(sys._MEIPASS, "convert", "rules", "default.json")
        if os.path.isfile(p):
            return p
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "default.json")


@functools.lru_cache(maxsize=1)
def _load_default_raw():
    with open(default_path(), encoding="utf-8") as f:
        return json.load(f)


def default_raw():
    return copy.deepcopy(_load_default_raw())


# ------------------------------------------------------------------ 校验 --
def _check_regex(pattern, where, errors):
    if not isinstance(pattern, str):
        errors.append("%s 应为正则字符串" % where)
        return
    try:
        re.compile(pattern)
    except re.error as e:
        errors.append("%s 正则语法错误：%s" % (where, e))


def _check_en_prefix(pattern, where, errors):
    if not isinstance(pattern, str) or not pattern:
        errors.append("%s 应为非空正则字符串" % where)
        return
    try:
        re.compile(pattern)
        re.compile(r"^(?:%s)(?=[a-z])" % pattern)
    except re.error as e:
        errors.append("%s 正则语法错误：%s" % (where, e))


def _check_nonempty_str(val, where, errors):
    if not isinstance(val, str) or not val.strip():
        errors.append("%s 应为非空字符串" % where)


def _check_policy_kind(val, where, errors):
    if not isinstance(val, str) or val not in POLICY_KINDS:
        errors.append("%s 应为合法物理类别（%s）" % (where, "/".join(sorted(POLICY_KINDS))))


def _check_str_map(val, where, errors):
    if not isinstance(val, dict):
        errors.append("%s 应为字典" % where)
        return
    for k, v in val.items():
        if v is not None and not isinstance(v, str):
            errors.append("%s.%s 应为字符串或 null" % (where, k))


def _is_list_patch(val):
    return isinstance(val, dict) and bool(val) and set(val).issubset({"append", "prepend", "remove"})


def _validate_list_or_patch(val, where, errors, elem_check=None):
    if isinstance(val, list):
        if elem_check:
            for i, it in enumerate(val):
                elem_check(it, "%s[%d]" % (where, i), errors)
        return
    if _is_list_patch(val):
        for op, items in val.items():
            if not isinstance(items, list):
                errors.append("%s.%s 应为列表" % (where, op))
                continue
            if elem_check and op != "remove":
                for i, it in enumerate(items):
                    elem_check(it, "%s.%s[%d]" % (where, op, i), errors)
        return
    errors.append("%s 应为列表或 {append/prepend/remove} 补丁对象" % where)


def _validate_combo_item(it, where, errors):
    if not (isinstance(it, list) and len(it) == 2):
        errors.append("%s 应为 [表情名或名列表, 权重]" % where)
        return
    cand, w = it
    if not (isinstance(cand, str) or (isinstance(cand, list) and cand and all(isinstance(x, str) for x in cand))):
        errors.append("%s[0] 应为字符串或字符串列表" % where)
    if not isinstance(w, (int, float)) or isinstance(w, bool) or not (0.0 <= float(w) <= 2.0):
        errors.append("%s[1] 权重应在 0～2 之间" % where)


def _check_num(val, lo, hi, where, errors, must_int=False):
    bad_t = (not isinstance(val, int) or isinstance(val, bool)) if must_int else (
        not isinstance(val, (int, float)) or isinstance(val, bool))
    if bad_t or not (lo <= float(val) <= hi):
        errors.append("%s 应在 %g～%g 之间" % (where, lo, hi))


def _validate_reparent_item(it, where, errors):
    if not isinstance(it, dict):
        errors.append("%s 应为对象" % where)
        return
    bad = sorted(set(it) - _REPARENT_KEYS)
    if bad:
        errors.append("%s 包含未知字段：%s" % (where, ", ".join(bad)))
    m = it.get("match")
    if not isinstance(m, str) or not m:
        errors.append("%s.match 应为非空正则字符串" % where)
    else:
        _check_regex(m, "%s.match" % where, errors)
    if it.get("exclude") is not None:
        _check_regex(it["exclude"], "%s.exclude" % where, errors)
    _check_nonempty_str(it.get("to"), "%s.to" % where, errors)


def _validate_mat_override(it, where, errors):
    if not isinstance(it, dict):
        errors.append("%s 应为对象" % where)
        return
    bad = sorted(set(it) - _MAT_OV_KEYS)
    if bad:
        errors.append("%s 包含未知字段：%s" % (where, ", ".join(bad)))
    m = it.get("match")
    if not isinstance(m, str) or not m:
        errors.append("%s.match 应为非空正则字符串" % where)
    else:
        _check_regex(m, "%s.match" % where, errors)
    if it.get("exclude") is not None:
        _check_regex(it["exclude"], "%s.exclude" % where, errors)
    for bk in ("double_sided", "outline"):
        if bk in it and it[bk] is not None and not isinstance(it[bk], bool):
            errors.append("%s.%s 应为布尔值" % (where, bk))
    if "alpha_mode" in it and it["alpha_mode"] is not None:
        if it["alpha_mode"] not in _MAT_ALPHA_MODES:
            errors.append("%s.alpha_mode 应为 OPAQUE / MASK / BLEND" % where)
    if "outline_width_mm" in it and it["outline_width_mm"] is not None:
        _check_num(it["outline_width_mm"], 0.0, 3.0, "%s.outline_width_mm" % where, errors)
    if "outline_color" in it and it["outline_color"] is not None:
        oc = it["outline_color"]
        if not (isinstance(oc, list) and len(oc) == 3
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) and 0.0 <= float(x) <= 1.0 for x in oc)):
            errors.append("%s.outline_color 应为 3 个 0～1 数值的 RGB 列表" % where)
    if "shade_shift" in it and it["shade_shift"] is not None:
        _check_num(it["shade_shift"], -1.0, 1.0, "%s.shade_shift" % where, errors)
    if "shade_toony" in it and it["shade_toony"] is not None:
        _check_num(it["shade_toony"], 0.0, 1.0, "%s.shade_toony" % where, errors)
    if "shade_scale" in it and it["shade_scale"] is not None:
        _check_num(it["shade_scale"], 0.0, 1.0, "%s.shade_scale" % where, errors)


def _validate_chain_override(it, where, errors):
    if not isinstance(it, dict):
        errors.append("%s 应为对象" % where)
        return
    bad = sorted(set(it) - _CHAIN_OV_KEYS)
    if bad:
        errors.append("%s 包含未知字段：%s" % (where, ", ".join(bad)))
    m = it.get("match")
    if not isinstance(m, str) or not m:
        errors.append("%s.match 应为非空正则字符串" % where)
    else:
        _check_regex(m, "%s.match" % where, errors)
    if it.get("exclude") is not None:
        _check_regex(it["exclude"], "%s.exclude" % where, errors)
    for bk in ("enabled", "collide"):
        if bk in it and it[bk] is not None and not isinstance(it[bk], bool):
            errors.append("%s.%s 应为布尔值" % (where, bk))
    if "kind" in it and it["kind"] is not None:
        _check_policy_kind(it["kind"], "%s.kind" % where, errors)
    if "pin_roots" in it and it["pin_roots"] is not None:
        _check_num(it["pin_roots"], 0, 8, "%s.pin_roots" % where, errors, must_int=True)
    if "center" in it and it["center"] is not None:
        _check_nonempty_str(it["center"], "%s.center" % where, errors)
    if "exclude_collider_roles" in it and it["exclude_collider_roles"] is not None:
        roles = it["exclude_collider_roles"]
        if not isinstance(roles, list):
            errors.append("%s.exclude_collider_roles 应为列表" % where)
        else:
            for j, r in enumerate(roles):
                if not isinstance(r, str) or r not in _COLLIDER_ROLE_BUCKETS:
                    errors.append("%s.exclude_collider_roles[%d] 应为 %s"
                                  % (where, j, "/".join(sorted(_COLLIDER_ROLE_BUCKETS))))
    for nk in _CHAIN_OV_NUM_KEYS:
        if nk in it and it[nk] is not None:
            lo, hi, _ = _POLICY_NUM_RANGES[nk]
            _check_num(it[nk], lo, hi, "%s.%s" % (where, nk), errors)


def validate_overlay(data):
    """校验单份规则 JSON，返回错误消息列表（空列表表示通过）。"""
    errors = []
    if not isinstance(data, dict):
        return ["顶层必须是 JSON 对象（{...}）"]

    ver = data.get("version")
    if ver is not None and (not isinstance(ver, int) or isinstance(ver, bool) or ver != SUPPORTED_VERSION):
        errors.append("不支持的规则版本 version=%r（当前支持 %d）" % (ver, SUPPORTED_VERSION))

    unknown = sorted(set(data) - TOP_KEYS)
    if unknown:
        errors.append("未知的顶层字段：%s" % ", ".join(unknown))

    when = data.get("when")
    if when is not None:
        if not isinstance(when, dict):
            errors.append("when 应为对象或 null")
        else:
            bad_w = sorted(set(when) - WHEN_KEYS)
            if bad_w:
                errors.append("when 包含未知字段：%s" % ", ".join(bad_w))
            for k, v in when.items():
                if v is None:
                    continue
                if k in WHEN_RE_KEYS:
                    _check_regex(v, "when.%s" % k, errors)
                elif k in WHEN_ALL_KEYS:
                    if not (isinstance(v, list) and bool(v) and all(isinstance(x, str) and x.strip() for x in v)):
                        errors.append("when.%s 应为非空字符串列表" % k)

    bones = data.get("bones")
    if bones is not None:
        if not isinstance(bones, dict):
            errors.append("bones 应为对象")
        else:
            bad_b = sorted(set(bones) - BONE_KEYS)
            if bad_b:
                errors.append("bones 包含未知字段：%s" % ", ".join(bad_b))
            for k in BONE_MAP_KEYS:
                if k in bones and bones[k] is not None:
                    _check_str_map(bones[k], "bones.%s" % k, errors)
            if "en_prefixes" in bones and bones["en_prefixes"] is not None:
                _validate_list_or_patch(bones["en_prefixes"], "bones.en_prefixes", errors, _check_en_prefix)
            if "reparent" in bones and bones["reparent"] is not None:
                _validate_list_or_patch(bones["reparent"], "bones.reparent", errors, _validate_reparent_item)

    expr = data.get("expressions")
    if expr is not None:
        if not isinstance(expr, dict):
            errors.append("expressions 应为对象")
        else:
            bad_e = sorted(set(expr) - EXPR_KEYS)
            if bad_e:
                errors.append("expressions 包含未知字段：%s" % ", ".join(bad_e))
            for k in EXPR_MAP_KEYS:
                if k in expr and expr[k] is not None:
                    _check_str_map(expr[k], "expressions.%s" % k, errors)
            combos = expr.get("combos")
            if combos is not None:
                if not isinstance(combos, dict):
                    errors.append("expressions.combos 应为字典")
                else:
                    for preset, parts in combos.items():
                        if preset not in COMBO_PRESETS:
                            errors.append("expressions.combos 包含不支持的预设：%s（支持：%s）"
                                          % (preset, "/".join(sorted(COMBO_PRESETS))))
                            continue
                        if parts is None:
                            continue
                        if not isinstance(parts, dict):
                            errors.append("expressions.combos.%s 应为 {brow/eye/mouth: [...]} 对象" % preset)
                            continue
                        for pk, pv in parts.items():
                            if pk not in PANEL_NUM:
                                errors.append("expressions.combos.%s.%s 面板名应为 brow / eye / mouth" % (preset, pk))
                                continue
                            if pv is not None:
                                _validate_list_or_patch(pv, "expressions.combos.%s.%s" % (preset, pk),
                                                        errors, _validate_combo_item)
            extras = expr.get("extras")
            if extras is not None:
                if not isinstance(extras, dict):
                    errors.append("expressions.extras 应为对象")
                else:
                    bad_ex = sorted(set(extras) - EXPR_EXTRA_KEYS)
                    if bad_ex:
                        errors.append("expressions.extras 包含未知字段：%s" % ", ".join(bad_ex))
                    for k in EXPR_EXTRA_RE_KEYS:
                        if k in extras and extras[k] is not None:
                            _check_regex(extras[k], "expressions.extras.%s" % k, errors)
                    for k in EXPR_EXTRA_LIST_KEYS:
                        if k in extras and extras[k] is not None:
                            _validate_list_or_patch(extras[k], "expressions.extras.%s" % k,
                                                    errors, _check_nonempty_str)

    mats = data.get("materials")
    if mats is not None:
        if not isinstance(mats, dict):
            errors.append("materials 应为对象")
        else:
            bad_m = sorted(set(mats) - MAT_KEYS)
            if bad_m:
                errors.append("materials 包含未知字段：%s" % ", ".join(bad_m))
            for k in MAT_BOOL_KEYS:
                if k in mats and not isinstance(mats[k], bool):
                    errors.append("materials.%s 应为布尔值" % k)
            if "outline_width_mm" in mats and mats["outline_width_mm"] is not None:
                _check_num(mats["outline_width_mm"], 0.0, 3.0, "materials.outline_width_mm", errors)
            if "overrides" in mats and mats["overrides"] is not None:
                _validate_list_or_patch(mats["overrides"], "materials.overrides", errors, _validate_mat_override)

    phys = data.get("physics")
    if phys is not None:
        if not isinstance(phys, dict):
            errors.append("physics 应为对象")
        else:
            bad_p = sorted(set(phys) - PHYS_KEYS)
            if bad_p:
                errors.append("physics 包含未知字段：%s" % ", ".join(bad_p))
            cls = phys.get("classify")
            if cls is not None:
                if not isinstance(cls, dict):
                    errors.append("physics.classify 应为对象")
                else:
                    bad_c = sorted(set(cls) - CLASSIFY_KEYS)
                    if bad_c:
                        errors.append("physics.classify 包含未知字段：%s" % ", ".join(bad_c))
                    for k, v in cls.items():
                        if k in CLASSIFY_KEYS and v is not None:
                            _check_regex(v, "physics.classify.%s" % k, errors)
            pols = phys.get("policies")
            if pols is not None:
                if not isinstance(pols, dict):
                    errors.append("physics.policies 应为对象")
                else:
                    for pname, pval in pols.items():
                        if pname not in POLICY_KINDS:
                            errors.append("physics.policies 包含未知类别：%s（支持：%s）"
                                          % (pname, "/".join(sorted(POLICY_KINDS))))
                            continue
                        if pval is None:
                            continue
                        if not isinstance(pval, dict):
                            errors.append("physics.policies.%s 应为对象" % pname)
                            continue
                        bad_pf = sorted(set(pval) - _POLICY_KEYS)
                        if bad_pf:
                            errors.append("physics.policies.%s 包含未知字段：%s" % (pname, ", ".join(bad_pf)))
                        for fk, fv in pval.items():
                            if fk == "collide":
                                if not isinstance(fv, bool):
                                    errors.append("physics.policies.%s.collide 应为布尔值" % pname)
                            elif fk in _POLICY_NUM_RANGES:
                                lo, hi, allow_none = _POLICY_NUM_RANGES[fk]
                                if fv is None and allow_none:
                                    continue
                                if not isinstance(fv, (int, float)) or isinstance(fv, bool) or not (lo <= float(fv) <= hi):
                                    errors.append("physics.policies.%s.%s 应在 %g～%g 之间" % (pname, fk, lo, hi))
            guards = phys.get("guards")
            if guards is not None:
                if not isinstance(guards, dict):
                    errors.append("physics.guards 应为对象")
                else:
                    bad_g = sorted(set(guards) - _GUARD_KEYS)
                    if bad_g:
                        errors.append("physics.guards 包含未知字段：%s" % ", ".join(bad_g))
                    for gk, gv in guards.items():
                        if gk in _GUARD_NUM_RANGES:
                            lo, hi, allow_none, must_int = _GUARD_NUM_RANGES[gk]
                            if gv is None and allow_none:
                                continue
                            bad_t = (not isinstance(gv, int) or isinstance(gv, bool)) if must_int else (
                                not isinstance(gv, (int, float)) or isinstance(gv, bool))
                            if bad_t or not (lo <= float(gv) <= hi):
                                errors.append("physics.guards.%s 应在 %g～%g 之间" % (gk, lo, hi))
                        elif gk in _GUARD_BOOL_KEYS:
                            if not isinstance(gv, bool):
                                errors.append("physics.guards.%s 应为布尔值" % gk)
                        elif gk == "shrink_leg_col_kinds" and gv is not None:
                            _validate_list_or_patch(gv, "physics.guards.shrink_leg_col_kinds",
                                                    errors, _check_policy_kind)
            ap = phys.get("autophys")
            if ap is not None:
                if not isinstance(ap, dict):
                    errors.append("physics.autophys 应为对象")
                else:
                    bad_a = sorted(set(ap) - AUTOPHYS_KEYS)
                    if bad_a:
                        errors.append("physics.autophys 包含未知字段：%s" % ", ".join(bad_a))
                    for k, v in ap.items():
                        if k in AUTOPHYS_KEYS and v is not None:
                            _check_regex(v, "physics.autophys.%s" % k, errors)
            covs = phys.get("chain_overrides")
            if covs is not None:
                _validate_list_or_patch(covs, "physics.chain_overrides", errors, _validate_chain_override)

    return errors


# ------------------------------------------------------------------ 合并 --
def _is_nullable_record_field(path):
    """定型结构体中的可空字段：JSON null 表示显式置空/关闭，而非从字典删除键。"""
    if path == ("materials", "outline_width_mm"):
        return True
    if len(path) == 3 and path[0] == "physics" and path[1] == "guards" and path[2] in _NULLABLE_GUARD_KEYS:
        return True
    if len(path) == 4 and path[0] == "physics" and path[1] == "policies" and path[3] == "omega_max":
        return True
    return False


def _merge_list(base, patch):
    if isinstance(patch, list):
        return copy.deepcopy(patch)
    out = copy.deepcopy(base) if isinstance(base, list) else []
    if "remove" in patch:
        rem = patch["remove"]
        out = [x for x in out if x not in rem]
    if "prepend" in patch:
        pre = []
        for x in patch["prepend"]:
            if x not in pre:
                pre.append(copy.deepcopy(x))
        out = pre + [x for x in out if x not in pre]
    if "append" in patch:
        for x in patch["append"]:
            if x not in out:
                out.append(copy.deepcopy(x))
    return out


def merge_data(base, overlay, _top=True, _path=()):
    """把 overlay 增量合并进 base（返回新 dict，不修改入参）。"""
    out = copy.deepcopy(base)
    if not isinstance(overlay, dict):
        return out
    for k, v in overlay.items():
        if _top and k in META_KEYS:
            continue
        child_path = _path + (k,)
        if v is None:
            if _is_nullable_record_field(child_path):
                out[k] = None
            else:
                out.pop(k, None)
        elif k in out and isinstance(out[k], list) and (isinstance(v, list) or _is_list_patch(v)):
            out[k] = _merge_list(out[k], v)
        elif k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = merge_data(out[k], v, _top=False, _path=child_path)
        elif _is_list_patch(v):
            out[k] = _merge_list([], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


# ---------------------------------------------------------- 编译后规则视图 --
def _normalize_combos(combos_dict):
    """JSON 具名面板字典 → expressions.COMBO 内部结构 {preset: [(panel_int, [(cand_or_tuple, weight)])]}。"""
    out = {}
    for preset, parts in (combos_dict or {}).items():
        if preset not in COMBO_PRESETS or not isinstance(parts, dict):
            continue
        seq = []
        for pname in ("brow", "eye", "mouth", "1", "2", "3"):
            if pname not in parts or not parts[pname]:
                continue
            pn = PANEL_NUM[pname]
            cands = []
            for item in parts[pname]:
                if not (isinstance(item, list) and len(item) == 2):
                    continue
                c, w = item
                cands.append((tuple(c) if isinstance(c, list) else c, float(w)))
            if cands:
                seq.append((pn, cands))
        if seq:
            out[preset] = seq
    return out


class RuleSet:
    """已合并、已编译的不可变规则快照（供转换管线各阶段只读消费）。"""

    def __init__(self, data, applied=()):
        self.data = data
        self.applied = tuple(applied)           # 实际套用的自定义规则文件名（不含 default）

        # ---- bones
        b = data.get("bones") or {}
        self.mmd_to_vrm = dict(b.get("mmd_to_vrm") or {})
        self.alt_to_vrm = dict(b.get("alt_to_vrm") or {})
        prefs = [p for p in (b.get("en_prefixes") or ()) if isinstance(p, str) and p]
        self.en_prefix_re = re.compile(r"^(?:%s)(?=[a-z])" % "|".join(prefs)) if prefs else re.compile(r"(?!)")
        self.en_bones = dict(b.get("en_bones") or {})
        self.en_limbs = dict(b.get("en_limbs") or {})
        self.en_fingers = dict(b.get("en_fingers") or {})
        self.bone_reparent = []
        for it in (b.get("reparent") or ()):
            if isinstance(it, dict) and it.get("match") and it.get("to"):
                self.bone_reparent.append({
                    "match": re.compile(it["match"], re.I),
                    "exclude": re.compile(it["exclude"], re.I) if it.get("exclude") else None,
                    "to": str(it["to"]).strip(),
                })

        # ---- expressions
        e = data.get("expressions") or {}
        self.preset_1_0 = dict(e.get("preset_1_0") or {})
        self.preset_0_x = dict(e.get("preset_0_x") or {})
        self.preset_cn = dict(e.get("preset_cn") or {})
        self.combos = _normalize_combos(e.get("combos"))
        ex = e.get("extras") or {}
        self.hl_off_re = re.compile(ex.get("hide_highlight_morph_re") or "(?!)", re.I)
        self.hl_mat_re = re.compile(ex.get("hide_highlight_mat_re") or "(?!)", re.I)
        self.hl_hi_re = re.compile(ex.get("hide_highlight_hi_re") or "(?!)", re.I)
        self.hl_eye_re = re.compile(ex.get("hide_highlight_eye_re") or "(?!)", re.I)
        self.hl_not_re = re.compile(ex.get("hide_highlight_not_re") or "(?!)", re.I)
        self.hl_exact_mats = frozenset(
            x.strip().lower() for x in (ex.get("hide_highlight_exact_mats") or ())
            if isinstance(x, str) and x.strip()
        )
        self.tongue = [x for x in (ex.get("tongue") or ()) if isinstance(x, str) and x.strip()]

        # ---- materials
        m = data.get("materials") or {}
        self.prune_dead_alpha0 = bool(m.get("prune_dead_alpha0", True))
        self.ignore_global_alpha_morph = bool(m.get("ignore_global_alpha_morph", True))
        ow = m.get("outline_width_mm")
        self.outline_width_mm = None if ow is None else float(ow)
        self.outline_skip_transparent = bool(m.get("outline_skip_transparent", False))
        self.mat_overrides = []
        for it in (m.get("overrides") or ()):
            if not (isinstance(it, dict) and it.get("match")):
                continue
            ov = {
                "match": re.compile(it["match"], re.I),
                "exclude": re.compile(it["exclude"], re.I) if it.get("exclude") else None,
            }
            for k in ("double_sided", "alpha_mode", "outline", "outline_width_mm",
                      "outline_color", "shade_shift", "shade_toony", "shade_scale"):
                if k in it and it[k] is not None:
                    ov[k] = [float(x) for x in it[k]] if k == "outline_color" else (
                        bool(it[k]) if k in ("double_sided", "outline") else (
                            str(it[k]) if k == "alpha_mode" else float(it[k])))
            self.mat_overrides.append(ov)

        # ---- physics
        p = data.get("physics") or {}
        self.phys_classify = {k: re.compile(v, re.I) for k, v in (p.get("classify") or {}).items() if v}
        self.phys_policies = copy.deepcopy(p.get("policies") or {})
        self.phys_guards = copy.deepcopy(p.get("guards") or {})
        self.phys_chain_overrides = []
        for it in (p.get("chain_overrides") or ()):
            if not (isinstance(it, dict) and it.get("match")):
                continue
            cov = {
                "match": re.compile(it["match"], re.I),
                "exclude": re.compile(it["exclude"], re.I) if it.get("exclude") else None,
            }
            for k in ("enabled", "collide"):
                if k in it and it[k] is not None:
                    cov[k] = bool(it[k])
            if it.get("kind") is not None:
                cov["kind"] = str(it["kind"])
            if it.get("pin_roots") is not None:
                cov["pin_roots"] = int(it["pin_roots"])
            if it.get("center") is not None:
                cov["center"] = str(it["center"]).strip()
            if it.get("exclude_collider_roles") is not None:
                cov["exclude_collider_roles"] = frozenset(str(x) for x in it["exclude_collider_roles"])
            for nk in _CHAIN_OV_NUM_KEYS:
                if nk in it and it[nk] is not None:
                    cov[nk] = float(it[nk])
            self.phys_chain_overrides.append(cov)
        ap = p.get("autophys") or {}
        self.auto_swing_re = re.compile(ap.get("swing_re") or "(?!)", re.I)
        self.auto_never_re = re.compile(ap.get("never_re") or "(?!)", re.I)
        self.auto_face_re = re.compile(ap.get("face_re") or "(?!)", re.I)
        self.auto_hair_re = re.compile(ap.get("hair_re") or "(?!)", re.I)
        self.auto_skirt_re = re.compile(ap.get("skirt_re") or "(?!)", re.I)


@functools.lru_cache(maxsize=1)
def default_ruleset():
    """缓存的默认规则快照（零自定义规则时直接复用，无开销）。"""
    return RuleSet(_load_default_raw(), applied=())


# ------------------------------------------------------------ 条件指纹匹配 --
def matches_when(when, model, path=None):
    """判定条件指纹 when 是否匹配当前 PMX/内存模型（全部指定条件 AND）。"""
    if not when:
        return True
    if when.get("file_re"):
        if not path:
            return False
        if not re.compile(when["file_re"], re.I).search(os.path.basename(str(path).replace("\\", "/"))):
            return False
    if not model:
        return not any(when.get(k) for k in ("bone_re", "mat_re", "morph_re", "comment_re", "name_re", "mat_all", "bone_all"))
    if when.get("bone_re"):
        pat = re.compile(when["bone_re"], re.I)
        if not any(pat.search(b.get("name") or "") or pat.search(b.get("name_en") or "")
                   for b in (model.get("bones") or ())):
            return False
    if when.get("bone_all"):
        have_b = set()
        for b in (model.get("bones") or ()):
            for k in ("name", "name_en"):
                s = (b.get(k) or "").strip().lower()
                if s:
                    have_b.add(s)
        if not all(x.strip().lower() in have_b for x in when["bone_all"]):
            return False
    if when.get("mat_re"):
        pat = re.compile(when["mat_re"], re.I)
        if not any(pat.search(m.get("name") or "") or pat.search(m.get("name_en") or "")
                   for m in (model.get("materials") or ())):
            return False
    if when.get("mat_all"):
        have_m = set()
        for m in (model.get("materials") or ()):
            for k in ("name", "name_en"):
                s = (m.get(k) or "").strip().lower()
                if s:
                    have_m.add(s)
        if not all(x.strip().lower() in have_m for x in when["mat_all"]):
            return False
    if when.get("morph_re"):
        pat = re.compile(when["morph_re"], re.I)
        if not any(pat.search(mo.get("name") or "") or pat.search(mo.get("name_en") or "")
                   for mo in (model.get("morphs") or ())):
            return False
    if when.get("comment_re"):
        pat = re.compile(when["comment_re"], re.I)
        text = (model.get("comment") or "") + "\n" + (model.get("comment_en") or "")
        if not pat.search(text):
            return False
    if when.get("name_re"):
        pat = re.compile(when["name_re"], re.I)
        text = (model.get("name") or "") + "\n" + (model.get("name_en") or "")
        if not pat.search(text):
            return False
    return True


# -------------------------------------------------------- 目录扫描与规则束 --
def _read_overlay_file(path):
    """读取并校验单份用户规则文件 → 元数据 + 解析后数据 dict。"""
    fname = os.path.basename(path)
    stem = os.path.splitext(fname)[0]
    info = {
        "file": fname,
        "path": os.path.abspath(path),
        "name": stem,
        "description": "",
        "ok": False,
        "errors": [],
        "sections": [],
        "conditional": False,
        "data": None,
    }
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        info["errors"] = [str(e)]
        return info
    errs = validate_overlay(data)
    if isinstance(data, dict):
        if isinstance(data.get("name"), str) and data["name"].strip():
            info["name"] = data["name"].strip()
        if isinstance(data.get("description"), str):
            info["description"] = data["description"].strip()
        info["sections"] = [k for k in SECTION_KEYS if k in data and data[k] is not None]
        info["conditional"] = bool(data.get("when"))
    if errs:
        info["errors"] = errs
        return info
    info["ok"] = True
    info["data"] = data
    return info


def scan_dir(rules_dir, disabled=()):
    """扫描用户规则目录中的所有 *.json 文件（按文件名排序），返回状态字典列表。"""
    if not rules_dir or not os.path.isdir(rules_dir):
        return []
    dis = set(disabled or ())
    out = []
    try:
        names = sorted(f for f in os.listdir(rules_dir)
                       if f.lower().endswith(".json") and os.path.isfile(os.path.join(rules_dir, f)))
    except OSError:
        return []
    for fn in names:
        info = _read_overlay_file(os.path.join(rules_dir, fn))
        info["enabled"] = fn not in dis
        out.append(info)
    return out


def compute_sig(entries):
    """按已启用且合法的规则文件列表计算内容指纹哈希（用于预览缓存失效判定）。"""
    h = hashlib.md5()
    h.update(b"v1")
    for it in entries:
        if not it.get("enabled") or not it.get("ok"):
            continue
        p = it["path"]
        try:
            with open(p, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        h.update(b"\x00")
        h.update(it["file"].encode("utf-8"))
        h.update(b"\x01")
        h.update(raw)
    return h.hexdigest()[:12]


def ensure_rules_dir(rules_dir):
    """确保规则目录存在；目录内还没有任何 .json 或示例模板时写入 example.json.disabled。"""
    os.makedirs(rules_dir, exist_ok=True)
    try:
        existing = os.listdir(rules_dir)
    except OSError:
        existing = []
    has_any = any(f.lower().endswith((".json", ".json.disabled")) for f in existing)
    ex_path = os.path.join(rules_dir, EXAMPLE_FILENAME)
    if not has_any and not os.path.exists(ex_path):
        try:
            with open(ex_path, "w", encoding="utf-8") as f:
                f.write(EXAMPLE_CONTENT)
        except OSError:
            pass
    return rules_dir


class RuleBundle:
    """加载后的规则层集合（支持按模型指纹求值出最终 RuleSet）。"""

    def __init__(self, entries):
        self.entries = list(entries)            # [{file, path, name, enabled, ok, errors, sections, conditional, data}]
        self.sig = compute_sig(self.entries)

    @classmethod
    def from_spec(cls, spec=None):
        """从纯 JSON spec / 文件路径 / 目录路径加载规则束。

        spec 支持：
          * None / {}                               → 仅内置 default
          * str（.json 文件或目录路径）               → 加载该文件或目录
          * list[str]                               → 依次加载文件/目录
          * dict {"dir": ..., "disabled": [...], "extra": [...]}
          * RuleBundle / RuleSet                    → 直接复用
        """
        if isinstance(spec, cls):
            return spec
        if not spec:
            return cls([])
        entries = []
        if isinstance(spec, str):
            paths = [spec]
            rules_dir, disabled = None, ()
        elif isinstance(spec, (list, tuple)):
            paths = list(spec)
            rules_dir, disabled = None, ()
        elif isinstance(spec, dict):
            rules_dir = spec.get("dir") or None
            disabled = spec.get("disabled") or ()
            extra = spec.get("extra") or ()
            paths = [extra] if isinstance(extra, str) else list(extra)
        else:
            return cls([])

        if rules_dir:
            entries.extend(scan_dir(rules_dir, disabled=disabled))
        for p in paths:
            if not p:
                continue
            if os.path.isdir(p):
                entries.extend(scan_dir(p, disabled=()))
            elif os.path.isfile(p):
                info = _read_overlay_file(p)
                info["enabled"] = True
                entries.append(info)
            else:
                entries.append({
                    "file": os.path.basename(p) or p,
                    "path": os.path.abspath(p),
                    "name": os.path.basename(p) or p,
                    "description": "",
                    "enabled": True,
                    "ok": False,
                    "errors": ["文件不存在：%s" % p],
                    "sections": [],
                    "conditional": False,
                    "data": None,
                })
        return cls(entries)

    def resolve_for_model(self, model=None, path=None, log=None):
        """针对给定模型合并所有启用且命中条件指纹的规则层，返回不可变 RuleSet。"""
        if not self.entries:
            return default_ruleset()
        active_ok = []
        for it in self.entries:
            if not it.get("enabled"):
                continue
            if not it.get("ok"):
                if log:
                    log("规则：%s 格式有误已跳过（%s）" % (it["file"], "；".join(it["errors"][:2])), "warn")
                continue
            when = (it["data"] or {}).get("when")
            if when and not matches_when(when, model, path=path):
                continue
            active_ok.append(it)
        if not active_ok:
            return default_ruleset()
        try:
            merged = default_raw()
            applied = []
            for it in active_ok:
                merged = merge_data(merged, it["data"])
                applied.append(it["file"])
            rs = RuleSet(merged, applied=applied)
        except Exception as e:  # noqa: BLE001
            if log:
                log("规则：合并或编译自定义规则失败，已回退默认规则（%s）" % e, "warn")
            return default_ruleset()
        if log and applied:
            log("规则：已应用 %d 个自定义规则（%s）" % (len(applied), "、".join(applied)))
        return rs


def resolve(rules=None, model=None, path=None, log=None):
    """统一入口：将 None / RuleSet / RuleBundle / spec dict / 路径解析为 RuleSet。"""
    if isinstance(rules, RuleSet):
        return rules
    if rules is None:
        return default_ruleset()
    return RuleBundle.from_spec(rules).resolve_for_model(model=model, path=path, log=log)
