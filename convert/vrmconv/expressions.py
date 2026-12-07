# -*- coding: utf-8 -*-
"""表情：PMX 顶点 / 材质表情（含グループ展开）→ morph target + VRM 表情（1.0 expressions / 0.x blendShapeGroups）。"""
import re
import unicodedata

from convert import rules as _rules
from formats import vrmio

from . import morphbake
from .materials import _lin_rgb, _mmd_color, _morph_material, m_alpha
from .mathutil import _m3vec

# 默认表情词典单一来源：convert/rules/default.json（支持通过 RuleSet 增量覆盖）
_DEF_RULES = _rules.default_ruleset()

# MMD 标准表情名 → VRM 预设
# 单眼眨眼（ウィンク…）不在表里：名字靠不住，按顶点在哪一边决定（wink_presets）
EXPR_1_0 = dict(_DEF_RULES.preset_1_0)
EXPR_0X = dict(_DEF_RULES.preset_0_x)

# 中文表情名（整张脸，单独对应一个预设；比日文名、英文名优先级低）。左右单眼的「左眨眼」等走 _WINK
EXPR_CN = dict(_DEF_RULES.preset_cn)

# 英文表情名（FBX 等转来的模型）→ VRM 1.0 预设。只在日文名没占用这个预设时才用。
#   VRChat：vrc.v_aa / vrc.blink_left    VRoid：Fcl_MTH_A / Fcl_EYE_Close_L / Fcl_ALL_Joy
#   Unity 酱：MTH_A / EYE_DEF_C（闭眼）    通用：blink、mouth_a、happy …
_EN_VOWEL = {"a": "aa", "aa": "aa", "i": "ih", "ih": "ih", "u": "ou", "ou": "ou",
             "e": "ee", "ee": "ee", "o": "oh", "oh": "oh"}
_EN_EMO = {"joy": "happy", "happy": "happy", "smile": "happy", "angry": "angry", "anger": "angry",
           "sorrow": "sad", "sad": "sad", "fun": "relaxed", "relaxed": "relaxed",
           "surprised": "surprised", "surprise": "surprised", "neutral": "neutral"}
_TO_0X = {"happy": "joy", "aa": "a", "ih": "i", "ou": "u", "ee": "e", "oh": "o", "sad": "sorrow",
          "relaxed": "fun", "blinkLeft": "blink_l", "blinkRight": "blink_r", "lookUp": "lookup",
          "lookDown": "lookdown", "lookLeft": "lookleft", "lookRight": "lookright"}


# 情绪预设组合眉 / 眼 / 嘴（像 VRoid 的 Fcl_ALL_*）。MMD 的情绪表情是按面板拆开的，
# 一个预设只对应一个表情时，sad / angry 只动眉毛、happy / surprised 只动眼睛，游戏里很弱。
# 每个部位：(PMX 面板：1 眉 / 2 目 / 3 口, [(候选表情名, 权重)]，取第一个模型里有的)。
# 闭眼类的眼睛表情（なごみ、笑い）不用半权重：很多模型是把瞳孔压扁来闭眼，一半时瞳孔缩成小点。
# 眼睛是闭着笑的预设（BLINK_BLEND）设 overrideBlink: blend，不然再眨眼会闭两遍；
# 别的预设不设——游戏播难过、生气时照样眨眼，blend 会把眨眼压没。
# 候选可以是一个名字，也可以是几个名字的元组（ARKit 的左右各一个：都有才算，一起用）；
# EN 是「英文部位名」：VRoid 的 Fcl_BRW_Angry / Fcl_EYE_Joy / Fcl_MTH_Sad、Mouth_Sad 之类（_en_part）。
# 每个部位按 MMD 名 → 英文部位名 → ARKit 的顺序找，取第一个模型里有的。
EN = "@en"
_L_R = lambda a: (a + "Left", a + "Right")        # noqa: E731  ARKit 的左右一对
COMBO = _DEF_RULES.combos
# 名字对应不上单个表情时的退路（1.0 名）：ARKit 的眨眼、口型（粗略：张嘴 / 嘟嘴 / 噘圆 / 咧嘴）。
# ARKit 的笑眼用 eyeBlink 半闭（eyeSquint 只抬下眼睑，很多模型几乎看不出来）。
# 第一项必须有，后面的有就加上
FALLBACK = {"blink": [(_L_R("eyeBlink"), 1.0)],
            "aa": [(("jawOpen",), 1.0)], "ou": [(("mouthPucker",), 1.0)],
            "oh": [(("mouthFunnel",), 1.0), (("jawOpen",), 0.3)],
            # mouthStretch 单用是嘴角往下拉的苦脸：e / i 要和 mouthSmile、一点张嘴混起来
            "ee": [(_L_R("mouthStretch"), 0.4), (_L_R("mouthSmile"), 0.4), (("jawOpen",), 0.25)],
            "ih": [(_L_R("mouthStretch"), 0.3), (_L_R("mouthSmile"), 0.3), (("jawOpen",), 0.12)]}
# VRM 0.x 没有 surprised 预设：和 VRoid 的 0.x 一样写成 unknown、名字叫 Surprised
BLINK_BLEND = {"happy", "relaxed"}
_COMBO_0X = {"happy": "joy", "angry": "angry", "sad": "sorrow", "relaxed": "fun", "surprised": None}
PRESETS_1 = {"happy", "angry", "sad", "relaxed", "surprised", "neutral", "aa", "ih", "ou", "ee", "oh",
             "blink", "blinkLeft", "blinkRight", "lookUp", "lookDown", "lookLeft", "lookRight"}
PRESETS_0 = {"neutral", "a", "i", "u", "e", "o", "blink", "joy", "angry", "sorrow", "fun",
             "lookup", "lookdown", "lookleft", "lookright", "blink_l", "blink_r"}


def _covers(big, small):
    """big 的偏移已经包含了 small（八成以上顶点相同、幅度一半以上）：两个一起用就动两遍。
    比如有的模型「ｷﾘｯ」「垂れ目」里自带了「怒り」「困る」的眉毛。"""
    shared = [v for v in small if v in big]
    if not small or len(shared) < 0.8 * len(small):
        return False
    a = sum(abs(big[v][0]) + abs(big[v][1]) + abs(big[v][2]) for v in shared)
    b = sum(abs(small[v][0]) + abs(small[v][1]) + abs(small[v][2]) for v in shared)
    return b > 0 and a >= 0.5 * b


def _key(name):
    """比较用的名字：全角半角统一（ｷﾘｯ = キリッ、２ = 2）、小写、去掉 blendShape. / vrc. 前缀和
    英文分隔符（_ . - 空格），结尾的 _L / _R 写成 left / right（eyeBlink_L = eyeBlinkLeft）。
    ∧ ω ▲ 这类符号表情名不动。"""
    s = unicodedata.normalize("NFKC", name or "").strip().lower()
    s = re.sub(r"^(?:blendshape\d*|vrc)\.", "", s)
    s = re.sub(r"[_.\- ]+([lr])$", lambda m: "left" if m.group(1) == "l" else "right", s)
    return re.sub(r"[_.\- ]+", "", s)


_TABLE_KEY = {True: {_key(n): p for n, p in EXPR_1_0.items()}, False: {_key(n): p for n, p in EXPR_0X.items()}}
_CN_KEY = {_key(n): p for n, p in EXPR_CN.items()}


def _delta_energy(d):
    """顶点偏移字典的总 L1 位移幅值（用于同名表情择优与单眼眨眼判定）。"""
    return sum(abs(x) + abs(y) + abs(z) for x, y, z in d.values()) if d else 0.0


class Lookup:
    """模型里的表情名索引：按 _key 找；找不到时认变体后缀 A / B / 1 / 2 / 3（怒りA、にこりB、笑い2），
    不认 L / R 这类单边的。多个候选命中同一个规范键时，优先选面板匹配、偏移非空且幅值更大的项。"""

    def __init__(self, names, deltas=None, panel=None, key_of=None):
        self.names = list(names)
        self._deltas = deltas or {}
        self._panel = panel or {}
        self._by_key_all = {}
        self.by_key = {}
        for n in self.names:
            k = key_of(n) if key_of is not None else _key(n)
            self._by_key_all.setdefault(k, []).append(n)
        for k, cands in self._by_key_all.items():
            self.by_key[k] = self._pick(cands, None)

    def _pick(self, cands, want_panel):
        if len(cands) == 1:
            return cands[0]

        def score(item):
            idx, n = item
            if want_panel is not None:
                p = self._panel.get(n)
                p_ok = 2 if p == want_panel else (1 if p in (0, 4, None) else 0)
            else:
                p_ok = 0
            e = _delta_energy(self._deltas.get(n))
            return (p_ok, 1 if e > 0 else 0, e, -idx)
        return max(enumerate(cands), key=score)[1]

    def get(self, cand, want_panel=None):
        k = _key(cand)
        cands = self._by_key_all.get(k)
        if cands:
            return self._pick(cands, want_panel) if want_panel is not None else self.by_key[k]
        for suf in ("a", "b", "1", "2", "3"):
            cands = self._by_key_all.get(k + suf)
            if cands:
                return self._pick(cands, want_panel) if want_panel is not None else self.by_key[k + suf]
        return None

    def all(self, cands, want_panel=None):
        """几个名字都有 → 实际名字的元组；缺一个就 None。"""
        got = tuple(self.get(c, want_panel=want_panel) for c in cands)
        return got if all(got) and len(set(got)) == len(got) else None


_EN_PART_WORD = {"brow": 1, "brw": 1, "eyebrow": 1, "eyebrows": 1,
                 "eye": 2, "eyes": 2, "mouth": 3, "mth": 3, "lip": 3, "lips": 3}
# 每种情绪的英文词，按优先顺序（嘴：smile 是抿嘴笑，laugh 是张嘴大笑，先用 smile）
_EN_FEEL_WORDS = {"happy": ["joy", "happy", "smile", "laugh"], "angry": ["angry", "anger", "mad"],
                  "sad": ["sorrow", "sad", "trouble", "worried", "worry"],
                  "relaxed": ["fun", "relaxed", "relax", "gentle"],
                  "surprised": ["surprised", "surprise", "shock", "wide"]}
_EN_SIDE = {"l", "r", "left", "right"}


def _en_words(name):
    """Fcl_BRW_Angry → [fcl, brw, angry]；Mouth_Smile1 → [mouth, smile]；eyeSmileLeft → [eye, smile, left]。"""
    s = unicodedata.normalize("NFKC", name or "")
    s = re.sub(r"([a-z])([A-Z])", r"_", s).lower()
    return [re.sub(r"\d+$", "", w) for w in re.split(r"[^a-z0-9]+", s) if w]


def _en_part(lookup, preset, part):
    """英文部位名里找「这个部位 + 这种情绪」的表情：VRoid 的 Fcl_EYE_Joy、通用的 Mouth_Sad 等。
    单边的（带 L / R）不算；有几个时按情绪词的优先顺序、再按模型里的顺序。"""
    best = None
    for k, n in enumerate(lookup.names):
        ws = _en_words(n)
        if not ws or set(ws) & _EN_SIDE or "all" in ws:
            continue
        parts = {_EN_PART_WORD[w] for w in ws if w in _EN_PART_WORD}
        feels = [i for i, w in enumerate(_EN_FEEL_WORDS[preset]) if w in ws]
        if parts == {part} and feels:
            rank = (min(feels), k)
            if best is None or rank < best[0]:
                best = (rank, n)
    return best[1] if best else None


def _covers_any(deltas, a, b):
    """两组表情（各是名字元组）动的是不是同一批顶点（任一方向 _covers）。"""
    def merged(names):
        out = {}
        for n in names:
            for v, d in deltas[n].items():
                o = out.get(v, (0.0, 0.0, 0.0))
                out[v] = (o[0] + d[0], o[1] + d[1], o[2] + d[2])
        return out
    da, db = merged(a), merged(b)
    return _covers(da, db) or _covers(db, da)


def combo_recipes(deltas, panel, lookup=None, rules=None):
    """→ {预设（1.0 名）: [(表情名, 权重, 部位 1 眉 / 2 目 / 3 口)]}（ARKit 左右一对时同一部位有两项）。

    deltas：表情名 → 顶点偏移（只算有顶点偏移的表情）；panel：表情名 → PMX 面板。
    每个部位按 COMBO 的候选顺序找（名字按 Lookup 规则匹配）。MMD 名的候选放在别的脸部面板
    （眉 / 目 / 口）时不算（比如眼睛面板的「喜び」不当眉毛）；「其他」面板不限制（有的模型眉毛放在那里）。
    和已选的部位动同一批顶点（_covers）的候选跳过、换下一个。至少两个部位找到才组合。
    """
    combo_table = rules.combos if rules is not None else COMBO
    lookup = lookup or Lookup(deltas)
    out = {}
    for p, parts in combo_table.items():
        got = []                              # [(名字元组, 权重, 部位)]
        for pn, cands in parts:
            for c, w in cands:
                if c == EN:
                    n = _en_part(lookup, p, pn)
                    names = (n,) if n else None
                elif isinstance(c, tuple):
                    names = lookup.all(c, want_panel=pn)
                else:
                    n = lookup.get(c, want_panel=pn)
                    names = (n,) if n and panel.get(n) in (pn, 0, 4, None) else None
                if not names or any(n not in deltas for n in names):
                    continue
                if all(not set(names) & set(g[0]) and not _covers_any(deltas, names, g[0]) for g in got):
                    got.append((names, w, pn))
                    break
        if len(got) >= 2:
            out[p] = [(n, w, pn) for names, w, pn in got for n in names]
    return out


_WINK = re.compile(r"ウィンク|ｳｨﾝｸ|wink", re.I)
_BLINK_SIDE = re.compile(r"(?:blink|eye_?close[d]?|eye_def_c)[._ ]?(?:l|r|left|right)$|[左右]眨眼|眨眼[左右]"
                         r"|(?:まばたき|瞬き)[._ ]?(?:l|r|左|右)$", re.I)


def _wink_rank(name):
    """单眼闭眼的表情 → 优先级（0 = 名字就是单眼闭眼：eyeBlinkLeft、blink_R、左眨眼；
    1 = ウィンク；2 = ウィンク２ 这类笑眼版）；不是单眼闭眼 → None。"""
    if _BLINK_SIDE.search(re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name or "")):
        return 0
    if _WINK.search(name or ""):
        return 2 if re.search(r"[2２]", name) else 1
    return None


def _wink_sides_idx(flat, vertices):
    """→ {("L" / "R", 优先级): flat 下标}，同一格取最前面的。

    MMD 惯例「ウィンク」闭左眼、「ウィンク右」闭右眼、「ウィンク２」是同一只眼的笑眼版，
    但不少模型不守（鸣潮的「ウィンク２」闭右眼，有的「ウィンク」闭右眼）；ARKit 的 eyeBlinkLeft
    是角色自己的左眼还是镜像也看工具。所以看顶点：PMX 里角色的左边是 +X，按 L1 位移幅值加权，
    九成以上位移在一边才算（不受对侧脸颊 1e-5 浮点噪声顶点干扰）。
    """
    out = {}
    v_compact = getattr(vertices, "is_compact", False)
    pnu = vertices.pnu if v_compact else None
    for i, (n, d, _, _) in enumerate(flat):
        rank = _wink_rank(n)
        if not d or rank is None:
            continue
        left = total = 0.0
        for v, off in d.items():
            mag = abs(off[0]) + abs(off[1]) + abs(off[2])
            total += mag
            if (pnu[v * 8] if v_compact else vertices[v]["pos"][0]) > 0:
                left += mag
        if total <= 1e-12:
            continue
        ratio = left / total
        side = "L" if ratio >= 0.9 else "R" if ratio <= 0.1 else None
        if side:
            out.setdefault((side, rank), i)
    return out


def _wink_sides(flat, vertices):
    """→ {("L" / "R", 优先级): 表情名}（兼容接口，内部按 flat 下标定位）。"""
    return {k: flat[i][0] for k, i in _wink_sides_idx(flat, vertices).items()}


# ---- 补充的自定义表情（add_extras）：名字统一，程序按名字就能找到
# 关掉眼睛高光的表情 / 高光材质 / 吐舌词典（与 default.json 同步）
_HL_OFF = _DEF_RULES.hl_off_re
_HL_MAT = _DEF_RULES.hl_mat_re
_HL_HI = _DEF_RULES.hl_hi_re
_HL_EYE = _DEF_RULES.hl_eye_re
_HL_NOT = _DEF_RULES.hl_not_re
_HL_EXACT = _DEF_RULES.hl_exact_mats
TONGUE = list(_DEF_RULES.tongue)


def _dead_alpha0_raw(model):
    """初始 alpha < 0.01 且模型中没有任何材质表情能把它显示出来的材质序号集合。"""
    mats = model["materials"]
    with_faces = [mi for mi, m in enumerate(mats) if m["faces"] >= 3]
    cands = {mi for mi in with_faces if m_alpha(mats[mi]) < 0.01}
    if not cands:
        return set()
    alive = set()
    for mo in model.get("morphs") or ():
        if mo.get("kind") != 8:
            continue
        ops = [(mi, op, vals, 1.0) for mi, op, vals in mo.get("offsets") or ()]
        for mi in list(cands - alive):
            r = _morph_material(mats[mi], ops, mi)
            if r is not None and r[0][3] > 0.01:
                alive.add(mi)
    dead = cands - alive
    return dead if len(dead) < len(with_faces) else set()


def _highlight_materials(model, prune_dead_alpha0=None, rules=None):
    """眼睛高光材质的序号：名字像高光（目光、ハイライト、eye hi、目hl …），或名字精确命中
    hide_highlight_exact_mats（如 hi / hi+ / Eyes+），或名字里有单独的 hi/hl 且像眼睛；
    头发高光和死 alpha=0 隐藏材质除外。"""
    hl_mat = rules.hl_mat_re if rules is not None else _HL_MAT
    hl_hi = rules.hl_hi_re if rules is not None else _HL_HI
    hl_eye = rules.hl_eye_re if rules is not None else _HL_EYE
    hl_not = rules.hl_not_re if rules is not None else _HL_NOT
    hl_exact = rules.hl_exact_mats if rules is not None else _HL_EXACT
    if prune_dead_alpha0 is None:
        prune_dead_alpha0 = rules.prune_dead_alpha0 if rules is not None else True
    tex = model.get("textures") or []
    dead = _dead_alpha0_raw(model) if prune_dead_alpha0 else set()
    out = []
    for mi, mat in enumerate(model["materials"]):
        name = mat.get("name") or ""
        t = mat.get("tex", -1)
        tname = tex[t].replace("\\", "/").rsplit("/", 1)[-1] if 0 <= t < len(tex) else ""
        if hl_not.search(name) or mat["faces"] < 3 or mi in dead:
            continue
        if name.strip().lower() in hl_exact or hl_mat.search(name) or \
                (hl_hi.search(name) and hl_eye.search(name)) or \
                (hl_eye.search(name) and hl_mat.search(tname)):
            out.append(mi)
    return out


def _collapse_morph(model, mats):
    """把这些材质的顶点各自收到所在那一块（相连的面）的中心：面积为 0，看不见了。
    → PMX 顶点表情的 offsets（和别的材质共用的顶点不动）。"""
    faces = model["faces"]
    owner = {}                       # 顶点 → 用到它的材质（只记是不是全在 mats 里）
    ranges, cur = [], 0
    for mi, mat in enumerate(model["materials"]):
        ranges.append((cur, cur + mat["faces"]))
        cur += mat["faces"]
    want = set(mats)
    for mi, (a, b) in enumerate(ranges):
        inside = mi in want
        for vi in faces[a:b]:
            owner[vi] = owner.get(vi, True) and inside
    parent = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for mi in mats:
        a, b = ranges[mi]
        for k in range(a, b - 2, 3):
            ra, rb, rc = find(faces[k]), find(faces[k + 1]), find(faces[k + 2])
            parent[rb] = ra
            parent[find(rc)] = ra
    groups = {}
    for vi in parent:
        if owner.get(vi):
            groups.setdefault(find(vi), []).append(vi)
    verts = model["vertices"]
    v_compact = getattr(verts, "is_compact", False)
    pnu = verts.pnu if v_compact else None
    offsets = []
    for vs in groups.values():
        if v_compact:
            n_vs = len(vs)
            cx = sum(pnu[v * 8] for v in vs) / n_vs
            cy = sum(pnu[v * 8 + 1] for v in vs) / n_vs
            cz = sum(pnu[v * 8 + 2] for v in vs) / n_vs
            for v in vs:
                vo = v * 8
                offsets.append((v, (cx - pnu[vo], cy - pnu[vo + 1], cz - pnu[vo + 2])))
        else:
            c = [sum(verts[v]["pos"][j] for v in vs) / len(vs) for j in range(3)]
            for v in vs:
                p = verts[v]["pos"]
                offsets.append((v, (c[0] - p[0], c[1] - p[1], c[2] - p[2])))
    return offsets


def add_extras(model, log, prune_dead_alpha0=None, rules=None):
    """补充两个自定义表情，加在 model["morphs"] 末尾（之后和别的表情一样转换）：

    hideHighlight  关掉眼睛高光：模型有对应的表情（「ハイライト消し」「eye hi off」…）就用它（几个合成一组）；
                   没有就按材质名找眼睛高光，生成一个把这些面收成一点的顶点表情
    tongue         吐舌：模型里「舌出し」「ぺろっ」等表情的一组副本
    模型已经有同名表情时不补。返回补上的名字。
    """
    hl_off = rules.hl_off_re if rules is not None else _HL_OFF
    tongue_list = rules.tongue if rules is not None else TONGUE
    morphs = model["morphs"]
    names = {mo["name"] for mo in morphs}
    added = []

    def group(name, subs):
        morphs.append({"name": name, "name_en": name, "panel": 4, "kind": 0, "offsets": [(i, 1.0) for i in subs]})
        added.append(name)

    if "hideHighlight" not in names:
        offs, seen_hl = [], set()
        for i, mo in enumerate(morphs):
            if not hl_off.search(mo["name"] or "") or not mo.get("offsets"):
                continue
            # 同名且效果完全一致的重复关高光表情去重；不同名或不同偏移的仍一并保留
            sig = (_key(mo["name"]), mo["kind"], repr(mo["offsets"]))
            if sig in seen_hl:
                continue
            seen_hl.add(sig)
            offs.append(i)
        if offs:
            group("hideHighlight", offs)
            log("表情：补充 hideHighlight（%s）" % " + ".join(morphs[i]["name"] for i in offs))
        else:
            mats = _highlight_materials(model, prune_dead_alpha0=prune_dead_alpha0, rules=rules)
            offsets = _collapse_morph(model, mats) if mats else []
            if offsets:
                morphs.append({"name": "hideHighlight", "name_en": "hideHighlight", "panel": 4, "kind": 1,
                               "offsets": offsets})
                added.append("hideHighlight")
                log("表情：补充 hideHighlight（隐藏材质 %s）"
                    % "、".join(model["materials"][mi]["name"] for mi in mats))
            elif any(mo["kind"] in (1, 0) for mo in morphs):
                log("表情：未找到眼睛高光材质或关闭高光的表情，未补充 hideHighlight")
    if "tongue" not in names:
        low = {}
        for i, mo in enumerate(morphs):
            low.setdefault((mo["name"] or "").strip().lower(), i)
        src = next((low[n.lower()] for n in tongue_list if n.lower() in low), None)
        if src is not None:
            group("tongue", [src])
            log("表情：补充 tongue（%s）" % morphs[src]["name"])
    return added


def _wink_presets_by_index(flat, vertices, is1):
    """单眼眨眼 → {flat 下标: blinkLeft / blinkRight}（0.x：blink_l / blink_r）；按 _wink_rank 的优先级。"""
    sides = _wink_sides_idx(flat, vertices)
    to = {"L": "blinkLeft" if is1 else "blink_l", "R": "blinkRight" if is1 else "blink_r"}
    out = {}
    for side in ("L", "R"):
        idx = next((sides[(side, r)] for r in (0, 1, 2) if (side, r) in sides), None)
        if idx is not None:
            out[idx] = to[side]
    return out


def wink_presets(flat, vertices, is1):
    """单眼眨眼 → {表情名: blinkLeft / blinkRight}（0.x：blink_l / blink_r）；按 _wink_rank 的优先级。"""
    return {flat[i][0]: p for i, p in _wink_presets_by_index(flat, vertices, is1).items()}


def _table_preset(name, is1, keys=(), table_key=None, cn_key=None, rules=None):
    """MMD 日文名、中文名 → 预设（按 _key 比较，ｷﾘｯ / キリッ、あ２ / あ2 都认）。
    keys：模型里所有表情名的 _key；给了的话也认变体后缀（啊2、まばたきA），前提是模型里没有不带后缀的那个。"""
    if table_key is None:
        table_key = ({_key(n): p for n, p in (rules.preset_1_0 if is1 else rules.preset_0_x).items()}
                     if rules is not None else _TABLE_KEY[is1])
    if cn_key is None:
        cn_key = {_key(n): p for n, p in rules.preset_cn.items()} if rules is not None else _CN_KEY
    tmap = table_key
    cmap = cn_key
    k = _key(name)
    if k not in tmap and k not in cmap:
        m = re.fullmatch(r"(.+?)[ab123]", k)
        if m and m.group(1) not in keys:
            k = m.group(1)
    p = tmap.get(k)
    if p:
        return p
    p = cmap.get(k)
    if p and not is1:
        p = _TO_0X.get(p, p)
        p = p if p in PRESETS_0 else None
    return p


def _preset_en(name, is1):
    s = (name or "").strip().lower().replace("-", "_").replace(" ", "_")
    s = re.sub(r"^blendshape\d*\.", "", s)
    p = None
    m = re.fullmatch(r"(?:.*[._])?(?:mth|mouth|v)[._]?(aa|ih|ou|ee|oh|a|i|u|e|o)", s) \
        or re.fullmatch(r"(aa|ih|ou|ee|oh|a|i|u|e|o)", s)
    if m:
        p = _EN_VOWEL[m.group(1)]
    elif re.search(r"mouth_?open$", s):
        p = "aa"
    elif re.fullmatch(r"(?:.*[._])?look_?(up|down|left|right)", s):
        p = "look" + re.fullmatch(r"(?:.*[._])?look_?(up|down|left|right)", s).group(1).capitalize()
    elif re.search(r"(blink|eye_?close[d]?|eye_def_c)[._]?(l|left)$", s):
        p = "blinkLeft"
    elif re.search(r"(blink|eye_?close[d]?|eye_def_c)[._]?(r|right)$", s):
        p = "blinkRight"
    elif re.search(r"(?:^|[._])(blink|eye_?close[d]?|eye_def_c)$", s):
        p = "blink"
    else:
        m = re.search(r"(?:^|[._])(?:all_|face_)?([a-z]+)$", s)
        if m and m.group(1) in _EN_EMO and (s == m.group(1) or re.search(r"(?:^|_)(?:fcl_)?all_|^face_", s)):
            p = _EN_EMO[m.group(1)]
    if p and not is1:
        p = _TO_0X.get(p, p)
        if p not in PRESETS_0:          # surprised 在 0.x 里不是预设
            p = None
    return p


def _flatten_morphs(morphs, model=None, extra_bone=None, weights=None,
                    human_b=None, alias=None, out_panels=None, log=None):
    """把顶点 / 骨骼 / UV / 材质表情（含グループ展开）整理成
    [(名字, {顶点: (dx,dy,dz)}, [(材质, 运算, 28 个值, 比率)], {顶点: (du,dv)})]。

    材质表情（kind 8）在 MMD 里常用来显示/隐藏部件（脸红、换道具），
    VRM 对应 expression 的 materialColorBinds。材质号 -1 表示所有材质。
    骨骼表情（kind 2）给了 model 时烘焙成顶点偏移（morphbake.BoneBaker）；
    仅驱动躯干/四肢大骨的绑定调姿骨骼表情（如 T-Pose / A-Pose / ElbowBlend）跳过不烘焙。
    UV 表情（kind 3）留给 build_expressions 换成贴图偏移。
    extra_bone：[(名字, 骨骼表情 offsets)]，追加的合成表情（视线），同样烘焙。
    weights：已经算好的不带付与别名的顶点权重（mesh.vertex_weights(..., {})），给了就不再算。
    out_panels：可选 list，按与返回值一一对应的顺序写入源 PMX 面板号（供重名表情精确匹配面板）。
    """
    baker = morphbake.BoneBaker(model, weights) if model is not None else None
    pose_skip = {i for i, mo in enumerate(morphs)
                 if morphbake.is_pose_bone_morph(mo, human_b, alias)} if human_b else set()
    cache = {}

    def resolve(i, seen):
        if i in seen:
            return {}, [], {}
        if i in cache:
            return cache[i]
        seen = seen | {i}
        mo = morphs[i]
        k = mo["kind"]
        if k == 1:
            d = {}
            for vi, off in mo["offsets"]:
                if abs(off[0]) + abs(off[1]) + abs(off[2]) > 1e-9:
                    d[vi] = (off[0], off[1], off[2])
            res = d, [], {}
        elif k == 2:
            if i in pose_skip:
                res = {}, [], {}
            else:
                res = (baker.deltas(mo["offsets"]) if baker else {}), [], {}
        elif k == 3:
            res = {}, [], {vi: (off[0], off[1]) for vi, off in mo["offsets"]
                           if abs(off[0]) + abs(off[1]) > 1e-9}
        elif k == 8:
            res = {}, [(mi, op, vals, 1.0) for mi, op, vals in mo["offsets"]], {}
        elif k == 0:
            out, mats, uvs = {}, [], {}
            for sub, rate in mo["offsets"]:
                if not (0 <= sub < len(morphs)) or abs(rate) < 1e-9:
                    continue
                sd, sm, su = resolve(sub, seen)
                for vi, d in sd.items():
                    ox, oy, oz = out.get(vi, (0.0, 0.0, 0.0))
                    out[vi] = (ox + d[0] * rate, oy + d[1] * rate,
                               oz + d[2] * rate)
                for vi, d in su.items():
                    ox, oy = uvs.get(vi, (0.0, 0.0))
                    uvs[vi] = (ox + d[0] * rate, oy + d[1] * rate)
                mats.extend((mi, op, vals, r * rate) for mi, op, vals, r in sm)
            res = out, mats, uvs
        else:
            res = {}, [], {}
        cache[i] = res
        return res

    out = []
    for i, mo in enumerate(morphs):
        if mo["kind"] not in (0, 1, 2, 3, 8):
            continue
        d, m, u = resolve(i, frozenset())
        if d or m or u:
            out.append((mo["name"], d, m, u))
            if out_panels is not None:
                out_panels.append(mo.get("panel", 4))
    for name, offsets in extra_bone or ():
        d = baker.deltas(offsets) if baker else {}
        if d:
            out.append((name, d, [], {}))
            if out_panels is not None:
                out_panels.append(4)
    if log and pose_skip:
        names = [morphs[i]["name"] or ("morph%d" % i) for i in sorted(pose_skip)]
        log("表情：跳过 %d 个调姿骨骼表情（%s），避免污染身体网格"
            % (len(names), "、".join(names[:6]) + ("…" if len(names) > 6 else "")))
    # 打破递归闭包 resolve 的自引用循环，立即释放 baker._weights / baker._users / cache
    resolve = None
    baker = None
    cache = None
    return out


def uniq_name(name, used):
    """name 已在 used 里时加 _2、_3 … 直到不重名。"""
    if name not in used:
        return name
    k = 2
    while "%s_%d" % (name, k) in used:
        k += 1
    return "%s_%d" % (name, k)


_REPORT_ORDER = ["happy", "angry", "sad", "relaxed", "surprised", "blink", "blinkLeft", "blinkRight",
                 "aa", "ih", "ou", "ee", "oh"]


def report(expr_preset, blend_groups, is1, log, sources0=None):
    """一行汇总：每个预设用了哪些表情（权重不是 1 的标 ×w），缺哪些。眨眼、「あ」缺了是警告。
    sources0：0.x 组合表情的组名 → 来源表情（「上+びっくり」；0.x 的 surprised 组名是 Surprised）。"""
    got, miss = [], []
    for p in _REPORT_ORDER:
        if is1:
            obj = expr_preset.get(p)
            src = obj and ((obj.get("extras") or {}).get("source") or p)
            ws = [b["weight"] for b in (obj or {}).get("morphTargetBinds", [])]
        else:
            p0 = _TO_0X.get(p, p) if p != "surprised" else None
            gr = next((g for g in blend_groups if g["presetName"] == p0 or
                       (p0 is None and g["name"] == "Surprised")), None)
            src = gr and ((sources0 or {}).get(gr["name"]) or gr["name"])
            ws = [b["weight"] / 100.0 for b in (gr or {}).get("binds", [])]
        if not src:
            miss.append(p)
            continue
        names = src.split("+") if len(ws) > 1 and len(src.split("+")) == len(ws) else [src]
        if len(names) == len(ws):
            src = " + ".join(n if abs(w - 1) < 1e-6 else "%s×%g" % (n, round(w, 3)) for n, w in zip(names, ws))
        got.append("%s ← %s" % (p, src))
    log("表情预设：" + ("；".join(got) or "无") + ("" if not miss else " · 未找到：" + "、".join(miss)),
        "warn" if {"blink", "aa"} & set(miss) else None)


def build_expressions(flat, prims, mats, mat_gidx, gb, xf, vmat, is1, sparse_morphs, log,
                      combo=True, hidden=(), flat_panels=None, rules=None):
    """表情 → 各 primitive 的 morph target + VRM 表情。

    flat：_flatten_morphs 的结果；prims：mesh.build_primitives 的结果（往 pr["tmap"] 里写 morph target）；
    UV 表情能表示成整个材质的缩放 + 偏移时写 textureTransformBinds（0.x：_MainTex_ST）；
    mats：materials.MaterialBuilder；vmat：T-pose 后每个顶点的混合旋转（表情偏移要跟着转）。
    combo：情绪预设组合眉 / 眼 / 嘴（COMBO）；原来单个对应的表情回到自定义表情。
    hidden：只做 morph target、不做表情的名字（视线表情的深度场，见 morphbake.split_gaze）。
    flat_panels：与 flat 一一对应的源 PMX 面板号列表（缺省时按表情名查 model["morphs"]）。
    返回 dict：target_names、preset / custom（1.0）、blend_groups（0.x）。
    绑定里的 index 先是全局的 morph target 序号、node / mesh 先写 0，分好网格后由
    mesh.remap_binds 改成各网格里的序号和网格节点。
    """
    table_key = ({_key(n): p for n, p in (rules.preset_1_0 if is1 else rules.preset_0_x).items()}
                 if rules is not None else _TABLE_KEY[is1])
    cn_key = {_key(n): p for n, p in rules.preset_cn.items()} if rules is not None else _CN_KEY
    materials = mats.model["materials"]
    target_names = []
    target_set = set()
    expr_preset = {}
    expr_custom = {}
    blend_groups = []
    sources0 = {}
    n_mat_expr = 0
    wink_by_idx = _wink_presets_by_index(flat, mats.model["vertices"], is1)
    # 日文名 / 中文名占用的预设，英文名不抢
    keys = {_key(n) for n, *_ in flat}
    jp_presets = {_table_preset(n, is1, keys, table_key, cn_key) for n, *_ in flat} - {None} | set(wink_by_idx.values())
    used_0x = set()
    mat_verts = None
    n_uv_expr = n_uv_bad = 0
    # 预先给每条带顶点偏移的表情分配与 target_names 一致的唯一键，同名表情各自保留独立偏移与面板号，
    # 供组合预设择优（面板匹配 > 非空 > 位移幅值更大）；单表情预设同样优先同名里偏移幅值最大的条目
    fallback_panel = {mo["name"]: mo.get("panel") for mo in mats.model["morphs"]}
    slot_of = {}                     # 唯一键 → morph target 序号（组合预设用）
    delta_of = {}                    # 唯一键 → 顶点偏移（组合时查重叠）
    panel_of = {}                    # 唯一键 → PMX 面板号
    raw_of = {}                      # 唯一键 → 原始 PMX 表情名
    entry_tkey = {}                  # flat 下标 → 唯一键
    best_by_name = {}                # 原始表情名 → (能量, -下标, 下标)
    seen_tkey = set()
    for i, (mname, deltas, _, _) in enumerate(flat):
        e = _delta_energy(deltas)
        if mname not in best_by_name or (e, -i) > best_by_name[mname][:2]:
            best_by_name[mname] = (e, -i, i)
        if deltas or mname in hidden:
            tk = uniq_name(mname, seen_tkey)
            seen_tkey.add(tk)
            entry_tkey[i] = tk
            if deltas:
                delta_of[tk] = deltas
                panel_of[tk] = (flat_panels[i] if flat_panels is not None and i < len(flat_panels)
                                else fallback_panel.get(mname))
                raw_of[tk] = mname
    lookup = Lookup(delta_of, deltas=delta_of, panel=panel_of, key_of=lambda n: _key(raw_of[n]))
    recipes = combo_recipes(delta_of, panel_of, lookup, rules=rules) if combo else {}

    # 顶点 → primitive 倒排表：大多数顶点仅属于 1 个 primitive，定长数组直查；极少数跨材质共享顶点落入 v_extra
    nv = len(mats.model["vertices"])
    for pr in prims:
        loc = pr["local"]
        if loc:
            mx_vi = max(loc) + 1
            if mx_vi > nv:
                nv = mx_vi
    v_prim = [-1] * nv
    v_loc = [0] * nv
    v_extra = {}
    for pi, pr in enumerate(prims):
        for vi, j in pr["local"].items():
            if v_prim[vi] == -1:
                v_prim[vi] = pi
                v_loc[vi] = j
            else:
                v_extra.setdefault(vi, []).append((pi, j))
    has_extra = bool(v_extra)
    # 若 xf 是纯对角线性变换（主链路恒成立），提取三轴系数直接内联乘法，省去几十万次闭包调用
    _e0 = xf((0.0, 0.0, 0.0))
    _ex = xf((1.0, 0.0, 0.0))
    _ey = xf((0.0, 1.0, 0.0))
    _ez = xf((0.0, 0.0, 1.0))
    _diag_xf = (_e0 == (0.0, 0.0, 0.0)
                and _ex[1] == 0.0 and _ex[2] == 0.0
                and _ey[0] == 0.0 and _ey[2] == 0.0
                and _ez[0] == 0.0 and _ez[1] == 0.0)
    _sx, _sy, _sz = _ex[0], _ey[1], _ez[2]

    def add_target(name, deltas):
        """一个 morph target → 序号。只写进它动得到的 primitive（pr["tmap"][序号] = accessor），
        其余的在分网格（mesh.group_meshes）后按需补零。"""
        slot = len(target_names)
        if deltas:
            hits = {}
            for vi, d in deltas.items():
                if vi < 0 or vi >= nv:
                    continue
                pi = v_prim[vi]
                if pi == -1:
                    continue
                if vmat is not None:
                    m = vmat[vi]
                    if m is not None:
                        x, y, z = d
                        d = (m[0] * x + m[1] * y + m[2] * z,
                             m[3] * x + m[4] * y + m[5] * z,
                             m[6] * x + m[7] * y + m[8] * z)
                # 偏移量也要乘缩放（xf 是纯线性变换，正好适用于偏移）。
                # 以前用 xf_dir 只翻了轴没缩放，偏移大了 1/scale≈12 倍，
                # 表情一开脸就拉成长刺。
                td = (d[0] * _sx, d[1] * _sy, d[2] * _sz) if _diag_xf else xf(d)
                lst = hits.get(pi)
                if lst is None:
                    hits[pi] = [(v_loc[vi], td)]
                else:
                    lst.append((v_loc[vi], td))
                if has_extra and vi in v_extra:
                    for pi2, j2 in v_extra[vi]:
                        lst2 = hits.get(pi2)
                        if lst2 is None:
                            hits[pi2] = [(j2, td)]
                        else:
                            lst2.append((j2, td))
            # 按 primitive 序号升序写 accessor，保持与原遍历顺序一致
            for pi in sorted(hits):
                pr = prims[pi]
                items = hits[pi]
                if sparse_morphs:
                    # 稀疏存储：一个表情通常只动几百个顶点，密集存储每个表情
                    # 每个 primitive 都要「顶点数 × 12 字节」
                    items.sort()
                    vals = []
                    ext = vals.extend
                    idxs = []
                    app = idxs.append
                    for j, td in items:
                        app(j)
                        ext(td)
                    acc = gb.add_sparse_accessor(pr["vcount"], idxs, vals, "VEC3")
                else:
                    arr = [0.0] * (pr["vcount"] * 3)
                    for j, td in items:
                        arr[j * 3:j * 3 + 3] = td
                    acc = gb.add_accessor(arr, vrmio.FLOAT, "VEC3", 34962)
                pr["tmap"][slot] = acc
        # Unity 的 BlendShape 名在一个网格内必须唯一，重名时 UniVRM 导入直接抛
        # 「Blend shape name already exists」中断（开拓者 PMX 里有两个「手前」）
        target_names.append(uniq_name(name, target_set))
        target_set.add(target_names[-1])
        return slot

    for i, (mname, deltas, ops, uvs) in enumerate(flat):
        slot = None
        if deltas or mname in hidden:
            slot = add_target(mname, deltas)
            slot_of[entry_tkey[i]] = slot
        if mname in hidden:
            continue

        # 材质表情 → 目标颜色（权重 1 时的漫反射 RGBA）
        colors = []
        for mi_, mat in enumerate(materials):
            if mi_ not in mat_gidx:
                continue
            r = _morph_material(mat, ops, mi_)
            if r is None:
                continue
            base = _mmd_color(mat["diffuse"], mat["ambient"])
            c = _mmd_color(*r)
            if max(abs(c[k] - base[k]) for k in range(4)) < 1e-6:
                continue
            lit_c, shade_c, _, _ = mats.lit_shade(mat, c)
            colors.append((mi_, lit_c, shade_c, max(abs(c[k] - base[k])
                                                    for k in range(3)) > 1e-6))
        # UV 表情 → 贴图缩放 + 偏移（只用于出现在网格里的材质）
        tex = []
        if uvs:
            if mat_verts is None:
                mat_verts = morphbake.material_vertices(mats.model)
            binds, bad = morphbake.uv_binds(mats.model, uvs, mat_verts)
            tex = [(mi_, sc, off) for mi_, sc, off in binds if mi_ in mat_gidx]
            n_uv_bad += bad
            if tex:
                n_uv_expr += 1
        if slot is None and not colors and not tex:
            continue
        if colors:
            n_mat_expr += 1

        preset = wink_by_idx.get(i)
        if preset is None and best_by_name[mname][2] == i:
            preset = _table_preset(mname, is1, keys, table_key, cn_key)
            if not preset and not _WINK.search(mname):
                preset = _preset_en(mname, is1)
                if preset in jp_presets:
                    preset = None
        if is1:
            obj = {"morphTargetBinds": ([{"node": 0, "index": slot,
                                          "weight": 1.0}]
                                        if slot is not None else []),
                   "materialColorBinds": [
                       b for mi_, c, sc, rgb in colors for b in (
                           [{"material": mat_gidx[mi_], "type": "color",
                             "targetValue": _lin_rgb(c)}] +
                           # targetValue 规范要求正好 4 个分量：UniVRM 直接读 [3]，
                           # 只写 RGB 会在导入时 IndexOutOfRange 中断
                           ([{"material": mat_gidx[mi_], "type": "shadeColor",
                              "targetValue": _lin_rgb(sc) + [1.0]}]
                            if rgb else []))],
                   "textureTransformBinds": [
                       {"material": mat_gidx[mi_], "scale": [sc[0], sc[1]], "offset": [off[0], off[1]]}
                       for mi_, sc, off in tex],
                   "isBinary": False}
            # 规范要求这些数组非空（minItems 1）：没有就不写
            for k_ in ("morphTargetBinds", "materialColorBinds", "textureTransformBinds"):
                if not obj[k_]:
                    del obj[k_]
            if preset and preset not in expr_preset:
                # 记下来源的 PMX 表情名：界面里重新指定预设表情（vrm_edit）时要用
                obj["extras"] = {"source": mname}
                expr_preset[preset] = obj
            else:
                # 自定义表情名必须唯一（PMX 里同名表情会互相覆盖）
                expr_custom[uniq_name(mname, set(expr_custom) | PRESETS_1)] = obj
        else:
            # 同一个预设只给第一个（「あ」「あ２」都是 a 时，第二个当自定义）
            if preset in used_0x:
                preset = None
            used_0x.add(preset)
            blend_groups.append({
                "name": mname,
                "presetName": preset or "unknown",
                "binds": ([{"mesh": 0, "index": slot, "weight": 100}]
                          if slot is not None else []),
                "materialValues": [
                    v for mi_, c, sc, rgb in colors for v in (
                        [{"materialName": mats.materials[mat_gidx[mi_]]["name"],
                          "propertyName": "_Color", "targetValue": c}] +
                        ([{"materialName":
                           mats.materials[mat_gidx[mi_]]["name"],
                           "propertyName": "_ShadeColor",
                           "targetValue": sc + [1.0]}]
                         if rgb else []))] + [
                    # Unity 的 UV 原点在左下：v' = sv·v + ov 换成 ST 是 (sv, 1 - sv - ov)
                    {"materialName": mats.materials[mat_gidx[mi_]]["name"],
                     "propertyName": "_MainTex_ST",
                     "targetValue": [s_[0], s_[1], o_[0], 1.0 - s_[1] - o_[1]]}
                    for mi_, s_, o_ in tex],
                "isBinary": False})
    if target_names:
        log("表情：导出 %d 个 morph target（%s存储）"
            % (len(target_names), "稀疏" if sparse_morphs else "密集"))
    if n_mat_expr:
        log("表情：%d 个包含材质变化（转为材质颜色绑定）" % n_mat_expr)
    if n_uv_expr:
        log("表情：%d 个 UV 表情转为贴图偏移" % n_uv_expr)
    if n_uv_bad:
        log("表情：%d 处 UV 表情不是整个材质统一平移 / 缩放，VRM 无法表示，已跳过" % n_uv_bad, "warn")

    for p, parts in recipes.items():
        label = "+".join(n for n, _, _ in parts)
        binds = [(slot_of[n], w) for n, w, _ in parts]
        if is1:
            old = expr_preset.pop(p, None)
            if old is not None:      # 原来单个对应的表情回到自定义表情，界面里还能选
                src = (old.pop("extras", None) or {}).get("source") or p
                expr_custom[uniq_name(src, set(expr_custom) | PRESETS_1)] = old
            obj = {"morphTargetBinds": [{"node": 0, "index": s, "weight": w} for s, w in binds],
                   "isBinary": False, "extras": {"source": label}}
            # 笑眼（已经闭着）时再眨眼会闭两遍（眼皮穿到脸颊里）。blend：情绪表情越强，眨眼越弱
            if p in BLINK_BLEND and any(pn == 2 for _, _, pn in parts):
                obj["overrideBlink"] = "blend"
            expr_preset[p] = obj
        else:
            p0 = _COMBO_0X.get(p)
            if p0:
                for gr in blend_groups:
                    if gr["presetName"] == p0:
                        gr["presetName"] = "unknown"
            name = uniq_name(label if p0 else p.capitalize(), {g["name"] for g in blend_groups})
            sources0[name] = label
            blend_groups.append({"name": name,
                                 "presetName": p0 or "unknown",
                                 "binds": [{"mesh": 0, "index": s, "weight": round(w * 100, 2)} for s, w in binds],
                                 "materialValues": [], "isBinary": False})
    # ---- 名字对应不上的预设：ARKit 的眨眼 / 口型（FALLBACK），眨眼再退一步用左右单眼合起来
    def add_multi(p, binds, label):
        if is1:
            expr_preset[p] = {"morphTargetBinds": [{"node": 0, "index": slot_of[n], "weight": w} for n, w in binds],
                              "isBinary": False, "extras": {"source": label}}
        else:
            blend_groups.append({"name": uniq_name(label, {g["name"] for g in blend_groups}),
                                 "presetName": _TO_0X.get(p, p),
                                 "binds": [{"mesh": 0, "index": slot_of[n], "weight": round(w * 100, 2)}
                                           for n, w in binds],
                                 "materialValues": [], "isBinary": False})

    def have(p):
        return p in expr_preset if is1 else any(g["presetName"] == _TO_0X.get(p, p) for g in blend_groups)

    for p, items in FALLBACK.items():
        first = lookup.all(items[0][0])
        if have(p) or not first:
            continue
        binds = [(n, items[0][1]) for n in first]
        for names, w in items[1:]:
            binds += [(n, w) for n in lookup.all(names) or ()]
        add_multi(p, binds, "+".join(n for n, _ in binds))
    by_side = {v: i for i, v in wink_by_idx.items()}
    lr_i = [by_side.get("blinkLeft" if is1 else "blink_l"), by_side.get("blinkRight" if is1 else "blink_r")]
    lr_tk = [entry_tkey.get(idx) if idx is not None else None for idx in lr_i]
    if not have("blink") and all(lr_tk) and all(tk in slot_of for tk in lr_tk):
        add_multi("blink", [(lr_tk[0], 1.0), (lr_tk[1], 1.0)], "+".join(raw_of[tk] for tk in lr_tk))
    report(expr_preset, blend_groups, is1, log, sources0)
    return {"target_names": target_names, "preset": expr_preset, "custom": expr_custom,
            "blend_groups": blend_groups}
