#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AutoDrama V3 · 命令行

子命令：
  probe                         探活 + 报蓝图与当前默认参数
  blueprints [--install]        列蓝图 / 首次安装自带蓝图
  assets   --board b.json       资产图：建画布 -> 跑 -> 落盘到项目文件夹
  videos   --board b.json       视频：读资产图 -> 建画布 -> 跑 -> 落盘
  expand   --in ui.json         把画布工作流展开成 API 图（排错用）

调试：加 --debug 或设 DRAMA_V3_DEBUG=1，每步打印编号信息。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comfy_graph as G  # noqa: E402

DEFAULTS = G.load_defaults()
KIND_LABEL = {"character": "人物", "scene": "场景", "prop": "道具"}


# --------------------------------------------------------------------------- #
# board / 路径
# --------------------------------------------------------------------------- #
def load_board(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        board = json.load(fh)
    if not board.get("name"):
        raise G.ComfyError("board.json 缺 name（剧名）")
    board.setdefault("title", board["name"])
    if not board.get("assets"):
        raise G.ComfyError("board.json 里 assets 是空的")
    for asset in board["assets"]:
        asset.setdefault("kind", "character")
        asset.setdefault("kind_label", KIND_LABEL.get(asset["kind"], asset["kind"]))
        if not asset.get("name") or not asset.get("prompt"):
            raise G.ComfyError(f"资产缺 name/prompt：{asset}")
    board = apply_standing_defaults(board)
    return board


def apply_standing_defaults(board: dict) -> dict:
    """补齐「本剧设定」。**面板 settings 是唯一真源**，技能不再把解析结果写回 board。

    用户 2026-12-04 明确：不是写死的默认值，而是**记住用户上次设的那套**——
    面板每次改设定都会写 `<output>/_短剧设定.json`，这里照着它补。

    2026-12-05 改：以前把解析出的 ratio/megapixels 写进 board.params、把 lang 写进
    board.lang 再落盘，下一轮这两个字段反过来压住面板（用户改画幅/语言不生效）。
    现在派生值只放在 `_prefs` / `_lang` 这类运行时字段里，`save_board` 会自动剥掉。
    优先级（画幅/像素）：命令行 > 本项目 settings（面板）> 记忆 > board.params > 蓝图。
    """
    prefs = load_user_prefs()
    pst = dict(prefs.get("settings") or {})
    board["_prefs"] = pst                      # 运行时用，不落盘
    if not board.get("style"):
        board["style"] = prefs.get("style") or DEFAULTS.get("style") or ""
    if not isinstance(board.get("params"), dict):
        board["params"] = {}

    # 语言：解析结果只放 _lang。settings 那边也写一份 —— 面板就是读 settings 显示的，
    # 写了才不至于「技能按英文写、面板显示中文」。
    board["_lang"] = resolve_lang(board, pst)
    st = dict(board.get("settings") or {})
    st["assetLang"] = board["_lang"]["asset"]
    st["videoLang"] = board["_lang"]["video"]
    board["settings"] = st
    G.dbg("语言", f"资产提示词={LANG_LABEL[board['_lang']['asset']]} "
                  f"视频提示词={LANG_LABEL[board['_lang']['video']]}")
    return board


def board_lang(board: dict) -> dict:
    """当前生效的语言（运行时值优先，其次老的 board.lang）。"""
    lang = board.get("_lang")
    if isinstance(lang, dict) and lang:
        return lang
    old = board.get("lang")
    return old if isinstance(old, dict) else {}


LANG_DEFAULT = {"asset": "zh", "video": "zh"}
LANG_LABEL = {"zh": "中文", "en": "英文"}
LANG_CHOICES = ("zh", "en")


def resolve_lang(board: dict, prefs_settings: dict = None) -> dict:
    """提示词写中文还是英文。

    优先级：**board.settings（面板「本剧设定」）> board 里的旧 lang > 面板记忆 > 中文**。
    面板是唯一真源 —— 2026-12-05 之前 board.lang 排在前面，一落盘就把面板改死的语言
    锁住了（用户在面板切英文，技能还按中文写）。
    """
    pst = prefs_settings if prefs_settings is not None else (load_user_prefs().get("settings") or {})
    bl = board.get("lang") if isinstance(board.get("lang"), dict) else {}
    bs = board.get("settings") if isinstance(board.get("settings"), dict) else {}
    out = {}
    for kind in ("asset", "video"):
        key = f"{kind}Lang"
        val = bs.get(key) or bl.get(kind) or pst.get(key) or LANG_DEFAULT[kind]
        out[kind] = val if val in LANG_CHOICES else LANG_DEFAULT[kind]
    return out


# 人物/场景/道具的前置词里「画面比例 4：3」这句必须跟着实际画幅走：
# 面板把资产画幅改成 1:1 时，提示词还写着 4:3，模型就按 4:3 构图再被裁（白跑一张）。
RATIO_HEAD_ZH = re.compile(r"^\s*画面比例\s*[^，,。\n]{1,40}[，,]\s*")
RATIO_HEAD_EN = re.compile(r"^\s*Aspect\s*ratio\s*[^,.\n]{0,40}[,.]\s*", re.I)


def ratio_label(ratio: str) -> str:
    """`4:3 (Standard)` -> `4:3`；认不出就原样返回（画幅枚举里本来就是这种写法）。"""
    m = re.match(r"\s*([0-9.]+\s*[:：]\s*[0-9.]+)", ratio or "")
    return m.group(1).replace("：", ":") if m else (ratio or "4:3")


def strip_ratio_head(text: str) -> str:
    """去掉开头「画面比例 X，」/「Aspect ratio X,」这一句。"""
    out = text or ""
    for rx in (RATIO_HEAD_ZH, RATIO_HEAD_EN):
        out = rx.sub("", out, count=1)
    return out


_BASES_CACHE = None


def prefix_bases() -> tuple:
    """所有「人物/场景/道具前置词」去掉画幅那句的骨架 —— 用来识别并替换旧前缀。"""
    global _BASES_CACHE
    if _BASES_CACHE is not None:
        return _BASES_CACHE
    bases = []
    for key in ("personPrefix", "personPrefixEn"):
        base = strip_ratio_head((DEFAULTS.get(key) or "").strip()).strip()
        if base:
            bases.append(base)
    for key in ("scopePrefix", "scopePrefixEn"):
        for val in (DEFAULTS.get(key) or {}).values():
            val = (val or "").strip()
            if val:
                bases.append(val)
    _BASES_CACHE = tuple(sorted(set(bases), key=len, reverse=True))
    return _BASES_CACHE


def asset_prefix(lang: str, ratio: str = None) -> tuple:
    """资产提示词的前置词 / 场景道具前缀，按语言取自 defaults.json。

    中文模式用老的模板，英文模式用 `personPrefixEn` / `scopePrefixEn`，免得多条中文
    前置词混进英文提示词。模板里的 `{ratio}` 按**实际画幅**填，不写死 4:3。
    """
    if lang == "en":
        tmpl = (DEFAULTS.get("personPrefixEn") or "").strip()
        scope = dict(DEFAULTS.get("scopePrefixEn") or {})
    else:
        tmpl = (DEFAULTS.get("personPrefix") or "").strip()
        scope = dict(DEFAULTS.get("scopePrefix") or {})
    if "{ratio}" in tmpl:
        r = ratio_label(ratio) if ratio else ratio_label(DEFAULTS.get("asset", {}).get("ratio"))
        tmpl = tmpl.replace("{ratio}", r)
    return tmpl, scope


PREFS_NAME = "_短剧设定.json"


def _output_root() -> str:
    """面板写记忆文件的位置 = ComfyUI 的 output 目录（跟项目文件夹同级）。"""
    root = os.environ.get("DRAMA3_ROOT")
    if root:
        return os.path.abspath(root)
    try:
        cr = G.Comfy().comfy_root()
    except Exception:  # noqa: BLE001
        cr = None
    return os.path.join(cr, "output") if cr else ""


def load_user_prefs() -> dict:
    """读面板记住的「上次用的设定」。读不到就当没有，不报错。"""
    root = _output_root()
    if not root:
        return {}
    path = os.path.join(root, PREFS_NAME)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001
        return {}
    if not isinstance(data, dict):
        return {}
    G.dbg("设定", f"读面板记忆 {path}：{data.get('style', '')[:18]}… "
                  f"{data.get('settings')} auto={data.get('auto')}")
    return data


def project_dir(board: dict, comfy=None) -> str:
    """项目目录 = **ComfyUI 的 output 目录**下的剧名夹：`<ComfyUI>/output/<剧名>`。

    用户 2026-12-04 明确要求：剧本.txt / 提示词.txt / 资产图 / 视频 都放在
    ComfyUI output 里那个剧名文件夹，跟 ComfyUI 自己生成的图在一起，不要往别的
    地方存（board 里写 `project` 也不认，免得又跑到工作区目录去）。

    需要临时改根目录时用环境变量 DRAMA3_ROOT（测试用），不靠 board 字段。
    """
    name = board["name"]
    root = os.environ.get("DRAMA3_ROOT")
    if not root and comfy is not None:
        cr = comfy.comfy_root()
        if cr:
            root = os.path.join(cr, "output")
    if not root:
        root = os.path.join(os.getcwd(), "output")
    return os.path.abspath(os.path.join(root, name))


KIND_CN = {"character": "人物", "scene": "场景", "prop": "物品"}


def save_board(path: str, board: dict) -> None:
    """写回 board.json，丢掉 _asset_params 这类运行时字段。"""
    clean = {k: v for k, v in board.items() if not k.startswith("_")}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- #
# 目录布局（用户 2026-12-06 定的规范）
#
#   <剧名>/
#     剧本/Post1剧本.txt     剧本/Post1board.json
#     剧本/Post2剧本.txt     剧本/Post2board.json
#     提示词/Post1提示词.txt  提示词/Post2提示词.txt
#     工作流/Post1资产.json   工作流/Post1视频.json
#     资产图/   视频/         ← 全剧共用（视频名 PTxxExx 里已经带部分号）
#
# 核心目的：做第 2 部分时绝不覆盖第 1 部分的剧本 / board / 提示词 / 工作流。
# 老项目（根下 board.json / 剧本.txt / 提示词.txt）跑一次自动迁到这套结构。
# --------------------------------------------------------------------------- #
DIR_SCRIPT = "剧本"
DIR_PROMPT = "提示词"
DIR_WF = "工作流"
SCRIPT_TXT = "剧本.txt"      # 仅老布局迁移时认这两个名字
PROMPT_TXT = "提示词.txt"

_POST_IN_NAME = re.compile(r"^post\s*(\d+)", re.I)


def post_name(no) -> str:
    """1 -> Post1。"""
    return f"Post{max(1, int(no or 1))}"


def post_no(val) -> int:
    """Post2 / post2 / 2 -> 2；认不出 -> 0。"""
    txt = str(val or "").strip()
    if txt.isdigit():
        return int(txt)
    m = _POST_IN_NAME.match(txt)
    return int(m.group(1)) if m else 0


def board_path(project: str, post) -> str:
    return os.path.join(project, DIR_SCRIPT, f"{post_name(post)}board.json")


def script_path(project: str, post) -> str:
    return os.path.join(project, DIR_SCRIPT, f"{post_name(post)}剧本.txt")


def prompt_path(project: str, post) -> str:
    return os.path.join(project, DIR_PROMPT, f"{post_name(post)}提示词.txt")


def wf_path(project: str, stage: str, post) -> str:
    """stage: 资产 / 视频。"""
    return os.path.join(project, DIR_WF, f"{post_name(post)}{stage}.json")


WF_SUBDIR = "sun"


def wf_remote(project: str, wf_name: str) -> str:
    """工作流写进 ComfyUI 时的相对路径：`sun/<剧名>/<文件名>`。

    用户 2026-12-06 要求：技能存到 ComfyUI 的工作流统一放
    `user/default/workflows/sun/<项目名>/`，一部剧一个文件夹 —— 别再全都摊在
    workflows 根目录上（原来几十个 `某某剧_资产生成.json` 混在一起）。
    实际落盘 = `<ComfyUI>/user/default/workflows/` + 这个相对路径。

    老版本直接写在 workflows 根（`workflows/<剧名>_Post1资产生成.json`），
    读取时仍认老位置（见 read_workflow），免得 --run-only 读不回以前建好的图。
    """
    name = os.path.basename(os.path.normpath(project))
    return f"{WF_SUBDIR}/{name}/{wf_name}"


def ensure_wf_dir(comfy, rel: str) -> None:
    """先把 `user/default/workflows/sun/<剧名>/` 建好。

    服务端 POST /userdata 未必替我们建目录，建不出来就跳过（真写失败会当场报错）。
    多用户模式下 user 目录可能不是 default，取不到就静默跳过，不阻塞出图。
    """
    parent = os.path.dirname(rel)
    if not parent:
        return
    try:
        root = comfy.comfy_root()
    except Exception:  # noqa: BLE001
        return
    if not root:
        return
    path = os.path.join(root, "user", "default", "workflows", *parent.split("/"))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as err:  # noqa: BLE001
        G.dbg("落盘", f"建工作流目录失败（不致命）：{path}：{err}")


def drop_legacy_split_workflows(comfy, title: str, project: str, post=1) -> list:
    """清掉旧版「一采 / 二采 各存一张」留下的工作流文件。

    2026-12-06 之前的两段式是两张画布：`<剧名>_PostN一采.json` / `_二采.json`；
    现在固定合成一张 `PostN两段式.json`（一采左列、二采右列）。这两张留在画布列表里，
    用户会以为还要分开跑一次，所以重建两段式时顺手删掉。

    只认这几个精确文件名（ComfyUI 的 sun/<剧名>/ 与老根目录各一份，外加项目 工作流/），
    别的工作流一律不碰。
    """
    names = [f"{title}_Post{post}一采.json", f"{title}_Post{post}二采.json"]
    local_names = [f"Post{post}一采.json", f"Post{post}二采.json"]
    gone = []
    try:
        root = comfy.comfy_root()
    except Exception:  # noqa: BLE001
        root = None
    if root:
        user_root = os.path.join(root, "user")
        kids = os.listdir(user_root) if os.path.isdir(user_root) else []
        for child in kids:
            wf_dir = os.path.join(user_root, child, "workflows")
            if not os.path.isdir(wf_dir):
                continue
            sub = os.path.join(wf_dir, WF_SUBDIR, os.path.basename(os.path.normpath(project)))
            for folder in (wf_dir, sub):
                for n in names:
                    p = os.path.join(folder, n)
                    if not os.path.isfile(p):
                        continue
                    try:
                        os.remove(p)
                        gone.append(p)
                    except OSError as err:  # noqa: BLE001
                        G.dbg("旧工作流", f"删不掉 {p}：{err}")
    for n in local_names:
        p = os.path.join(project, DIR_WF, n)
        if not os.path.isfile(p):
            continue
        try:
            os.remove(p)
            gone.append(p)
        except OSError as err:  # noqa: BLE001
            G.dbg("旧工作流", f"删不掉 {p}：{err}")
    if gone:
        print("已清掉旧版单独一采/二采工作流："
              + "、".join(os.path.basename(g) for g in gone))
    return gone


def read_workflow(comfy, project: str, wf_name: str, stage: str, post):
    """按「sun/<剧名>/ > workflows 根 > 项目 工作流/ 」的顺序找已建好的工作流。"""
    for rel in (wf_remote(project, wf_name), wf_name):
        text = comfy.read_userdata("workflows", rel)
        if text is not None:
            G.dbg("读取", f"工作流命中 workflows/{rel}")
            return text
    local = wf_path(project, stage, post)
    if os.path.isfile(local):
        G.dbg("读取", f"工作流命中项目本地 {local}")
        return open(local, "r", encoding="utf-8").read()
    return None


def _ensure_post_dirs(project: str) -> None:
    for d in (DIR_SCRIPT, DIR_PROMPT, DIR_WF):
        os.makedirs(os.path.join(project, d), exist_ok=True)

# --------------------------------------------------------------------------- #
# 分批做同一部剧：各部分独立 board，共用资产（见 merge_into_project）
# --------------------------------------------------------------------------- #
KIND_PREFIX = {"character": "c", "scene": "s", "prop": "p"}


def _next_asset_id(kind: str, used) -> str:
    pre = KIND_PREFIX.get(kind or "character", "c")
    n = 1
    while f"{pre}{n}" in used:
        n += 1
    return f"{pre}{n}"


def seg_id(ep, idx) -> str:
    """段落编号：`PT01E01` = 第 1 部分第 1 段（用户 2026-12-04 定的视频命名）。

    视频文件名就是它：`视频/PT02E03.mp4`。
    """
    return f"PT{max(1, int(ep)):02d}E{max(1, int(idx)):02d}"


def parse_seg_id(sid) -> tuple:
    """`PT02E03` -> (2, 3)；老格式 `P07` -> (1, 7)；认不出 -> (0, 0)。"""
    t = str(sid or "").strip().upper()
    m = re.match(r"^PT(\d+)E(\d+)$", t)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.match(r"^P(\d+)$", t)
    if m:
        return 1, int(m.group(1))
    return 0, 0


def normalize_segment_ids(board: dict, project: str = None, start_ep: int = None) -> dict:
    """把 segments 的 id 统一成 `PTxxExx`：按 ep 分组，组内从 E01 顺序编号。

    - `start_ep=2` 时整批都算第 2 部分（分批续写用）；
    - 传了 project 就把 `视频/旧id.mp4` 一起改名，老项目升级不会丢片。
    """
    segs = board.get("segments") or []
    if not segs:
        return board
    counter, renamed = {}, []
    for s in segs:
        sep = int(start_ep) if start_ep else int(s.get("ep") or 1)
        counter[sep] = counter.get(sep, 0) + 1
        old, new = (s.get("id") or ""), seg_id(sep, counter[sep])
        s["ep"] = sep
        if old and old != new:
            renamed.append((old, new))
        s["id"] = new
    if renamed and project:
        for old, new in renamed:
            for ext in (".mp4", ".webm", ".mov"):
                src = os.path.join(project, "视频", f"{old}{ext}")
                if os.path.isfile(src):
                    try:
                        os.replace(src, os.path.join(project, "视频", f"{new}{ext}"))
                    except OSError:
                        pass
    if renamed:
        G.dbg("编号", f"{len(renamed)} 段重编：" +
              "、".join(f"{o}→{n}" for o, n in renamed[:4]) +
              ("…" if len(renamed) > 4 else ""))
    return board


def merge_into_project(board: dict, project: str, post=None) -> dict:
    """把「同一部剧的其他部分」的资产继承过来（资产共用），段落各归各部分。

    用户 2026-12-06 改结构后的语义：
    - **每部分一份 board**（`剧本/Post1board.json`、`剧本/Post2board.json`），
      第二部分的段落绝不写进第一部分的 board，反之亦然。
    - 资产图全剧共用（`资产图/<名字>.png`）：同名资产沿用旧部分的 id / 提示词 / 图，
      不重跑；新资产补一个不冲突的 id（c4 / s2 / p1…），refs 映射过去。
    - settings / style / title / auto 这类「本剧级」的东西，本部分没写就继承别处的。
    - 段落编号一律按部分号起：`PT02E01`、`PT02E02`…（视频文件名就是它）。

    只想重做某一部分时加 `--fresh` 就不调这个函数。
    """
    post = post_no(post) or post_no(board.get("post")) or 1
    board["post"] = post
    normalize_segment_ids(board, project, start_ep=post)

    others, seen = [], set()
    d = os.path.join(project, DIR_SCRIPT)
    if os.path.isdir(d):
        for f in sorted(os.listdir(d)):
            m = re.match(r"^(post\s*\d+)board\.json$", f, re.I)
            if not m or post_no(m.group(1)) == post:
                continue
            try:
                with open(os.path.join(d, f), "r", encoding="utf-8") as fh:
                    others.append(json.load(fh))
                seen.add(post_no(m.group(1)))
            except Exception as err:  # noqa: BLE001
                G.dbg("合并", f"{f} 读不了：{err}")
    root_board = os.path.join(project, "board.json")
    if post != 1 and os.path.isfile(root_board):
        try:
            with open(root_board, "r", encoding="utf-8") as fh:
                others.append(json.load(fh))
            seen.add(1)
        except Exception:  # noqa: BLE001
            pass

    if not others:
        G.dbg("合并", f"还没有别的部分，Post{post} 按第一批处理")
        return board

    all_assets = [a for ob in others for a in (ob.get("assets") or [])]
    by_name = {}
    for a in all_assets:
        if a.get("name"):
            by_name.setdefault(a["name"], a)
    used_ids = {a.get("id") for a in all_assets if a.get("id")}
    id_map, added = {}, []
    for a in board.get("assets") or []:
        hit = by_name.get(a.get("name"))
        if hit:
            id_map[a.get("id")] = hit.get("id")
            # 图共用：文件路径照旧部分的写，提示词本部分有自己的就用自己的
            if hit.get("file"):
                a["file"] = hit["file"]
            if not (a.get("prompt") or "").strip() and (hit.get("prompt") or "").strip():
                a["prompt"] = hit["prompt"]
            continue
        old_id = a.get("id") or ""
        aid = old_id
        if not aid or aid in used_ids:
            aid = _next_asset_id(a.get("kind"), used_ids)
        id_map[old_id] = aid
        a["id"] = aid
        used_ids.add(aid)
        added.append(f"{aid} {a.get('name')}")

    for s in board.get("segments") or []:
        s["refs"] = [id_map.get(r, r) for r in (s.get("refs") or [])]

    def _inherit(key):
        if board.get(key):
            return
        for ob in others:
            if ob.get(key):
                board[key] = ob[key]
                return

    for key in ("settings", "style", "title", "auto"):
        _inherit(key)

    print(f"分批合并：资产 {len(board.get('assets') or [])} 个"
          + (f"（新增 {'、'.join(added)}）" if added else "（全部复用已有图）")
          + f"，本部分 {len(board.get('segments') or [])} 段"
          + (f"，已看过 {len(seen)} 个部分" if seen else ""))
    G.dbg("合并", f"Post{post}：资产复用 {len(id_map) - len(added)}，新增 {len(added)}")

    board["_prefs"] = board.get("_prefs") or {}
    board["_lang"] = resolve_lang(board, board["_prefs"])
    return board


def _write_if_changed(path: str, text: str) -> bool:
    """幂等写文件：内容一样就不动 mtime。"""
    old = None
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old = fh.read()
        except Exception:  # noqa: BLE001
            old = None
    if old == text:
        return False
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return True


def _migrate_legacy(project: str) -> None:
    """把旧格式（剧本*.md / 资产提示词.md）迁到新格式，只动技能自己生成的那几个文件。"""
    try:
        names = sorted(os.listdir(project))
    except OSError:
        return
    for f in names:
        low = f.lower()
        if not (low.startswith("剧本") and low.endswith(".md")):
            continue
        new = os.path.join(project, f[:-3] + ".txt")
        if os.path.isfile(new):
            continue
        src = os.path.join(project, f)
        try:
            os.replace(src, new)
            G.dbg("迁移", f"{f} -> {os.path.basename(new)}")
        except OSError as err:  # noqa: PERF203
            G.dbg("迁移", f"{f} 改名失败：{err}")


def migrate_project(project: str, quiet: bool = False) -> bool:
    """老布局 -> 新布局（按 Post1 归档）。跑一次就够，重复跑无副作用。

    根下  board.json / 剧本.txt / 剧本_02.txt / 提示词.txt / 工作流/资产.json
        -> 剧本/Post1board.json / 剧本/Post1剧本.txt / 剧本/Post2剧本.txt
           / 提示词/Post1提示词.txt / 工作流/Post1资产.json
    搬之前先把这些文件复制到 `_旧布局备份_<时间戳>/`（保留相对路径），能回滚。
    """
    root_board = os.path.join(project, "board.json")
    if not os.path.isfile(root_board):
        return False
    _ensure_post_dirs(project)
    bak = os.path.join(project, "_旧布局备份_" + time.strftime("%Y%m%d_%H%M%S"))

    moves = []

    def _plan(src, dst):
        if os.path.isfile(src):
            moves.append((src, dst))

    _plan(root_board, board_path(project, 1))
    try:
        names = sorted(os.listdir(project))
    except OSError:
        names = []
    for f in names:
        low = f.lower()
        if not low.startswith("剧本") or not low.endswith((".txt", ".md")):
            continue
        tail = os.path.splitext(f)[0][2:].strip("_- .")
        no = int(tail) if tail.isdigit() else 1
        _plan(os.path.join(project, f), script_path(project, no))
    _plan(os.path.join(project, PROMPT_TXT), prompt_path(project, 1))
    _plan(os.path.join(project, "资产提示词.md"), prompt_path(project, 1))
    _plan(os.path.join(project, DIR_WF, "资产.json"), wf_path(project, "资产", 1))
    _plan(os.path.join(project, DIR_WF, "视频.json"), wf_path(project, "视频", 1))

    done = []
    for src, dst in moves:
        if os.path.isfile(dst):
            G.dbg("迁移", f"{os.path.relpath(dst, project)} 已存在，跳过 {os.path.basename(src)}")
            continue
        rel = os.path.relpath(src, project)
        try:
            bdst = os.path.join(bak, rel)
            os.makedirs(os.path.dirname(bdst), exist_ok=True)
            shutil.copy2(src, bdst)
        except OSError as err:
            G.dbg("迁移", f"备份 {rel} 失败：{err}（不搬它，免得丢）")
            continue
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src, dst)
            done.append(rel)
        except OSError as err:
            G.dbg("迁移", f"{rel} 搬不动：{err}")

    if done and not quiet:
        print(f"项目整理成新结构：{len(done)} 个文件归到 {DIR_SCRIPT}/ {DIR_PROMPT}/ {DIR_WF}/"
              f"（旧文件已备份在 {os.path.basename(bak)}/）")
    G.dbg("迁移", f"搬了 {len(done)} 个，备份目录 {os.path.basename(bak)}")
    return bool(done)


def _prompt_doc(board: dict) -> str:
    """提示词.txt 的正文：资产提示词 + 视频提示词，一份文件看全。"""
    ap = board.get("_asset_params") or {}
    vp = board.get("_video_params") or {}
    bar = "=" * 60
    lines = [f"{board['name']} · 提示词", ""]
    if ap or vp:
        lines += [f"资产图：画幅 {ap.get('ratio', '')}，{ap.get('mp', '')}MP，{ap.get('steps', '')} 步",
                  f"视频：画幅 {vp.get('ratio', '')}，{vp.get('mp', '')}MP，{vp.get('steps', '')} 步",
                  ""]
    lang = board_lang(board)
    if lang:
        lines += [f"提示词语言：资产 {LANG_LABEL.get(lang.get('asset'), lang.get('asset'))}"
                  f" · 视频 {LANG_LABEL.get(lang.get('video'), lang.get('video'))}", ""]
    if board.get("style"):
        lines += [f"画风：{board['style']}", ""]

    lines += [bar, "一、资产提示词", bar, ""]
    if board.get("assets"):
        for a in board["assets"]:
            lines += [f"[{a['id']}] {a['name']}（{KIND_CN.get(a['kind'], a['kind'])}）",
                      (a.get("prompt") or "").strip(), ""]
    else:
        lines += ["（还没有资产）", ""]

    segs = board.get("segments") or []
    total = sum(float(s.get("sec") or s.get("duration") or 0) for s in segs)
    names = {a["id"]: a["name"] for a in board.get("assets") or []}
    lines += [bar, f"二、视频提示词（共 {len(segs)} 段，合计 {round(total, 1)} 秒）", bar, ""]
    if not segs:
        lines += ["（还没有分段）", ""]
    for i, s in enumerate(segs):
        refs = "、".join(names.get(r, r) for r in (s.get("refs") or [])) or "无"
        sec = s.get("sec") or s.get("duration") or ""
        head = f"[{s.get('id') or seg_id(1, i + 1)}] {s.get('title') or ''}".strip()
        lines += [head, f"时长 {sec} 秒 · 参考图：{refs}",
                  (s.get("prompt") or "（待写）").strip(), ""]
    return "\n".join(lines).rstrip() + "\n"


def write_project_docs(project: str, board: dict) -> None:
    """把这一部分的剧本 / 提示词落成文件 —— 短剧面板读的就是这堆文件。

    路径按部分分开：`剧本/Post2剧本.txt`、`提示词/Post2提示词.txt`，
    做第二部分绝不覆盖第一部分。资产图 / 视频 是全剧共用，不在这里管。
    幂等：内容没变不动文件，免得面板以为一直在更新。
    """
    post = post_no(board.get("post")) or 1
    _ensure_post_dirs(project)
    _migrate_legacy(project)

    # 剧本：这一部分已经有文件就不覆盖（用户在面板里改过的正文优先）
    spath = script_path(project, post)
    script = (board.get("script") or "").strip()
    if script and not os.path.isfile(spath):
        _write_if_changed(spath, board["script"].strip() + "\n")
        G.dbg("面板", f"已写 {os.path.basename(spath)}")

    pth = prompt_path(project, post)
    changed = _write_if_changed(pth, _prompt_doc(board))
    if changed:
        G.dbg("面板", f"已写 {os.path.basename(pth)}（{len(board.get('assets') or [])} 个资产，"
                     f"{len(board.get('segments') or [])} 段）")

    # 实际用的参数写进 settings，面板显示的才是真跑的值
    def _mp(v):
        s = str(v)
        return s if s.upper().endswith("MP") else f"{s}MP"

    st = dict(board.get("settings") or {})
    ap = board.get("_asset_params") or {}
    vp = board.get("_video_params") or {}
    for src, rk, mk in ((ap, "assetRatio", "assetMP"), (vp, "videoRatio", "videoMP")):
        if src.get("ratio"):
            st[rk] = src["ratio"]
        if src.get("mp"):
            st[mk] = _mp(src["mp"])
    if board.get("style"):
        st.setdefault("style", board["style"])
    board["settings"] = st

    # board.params 只作兜底（面板 settings 优先），同步成这一轮真用的值，
    # 免得 board 里留着旧数字被人当成「设定」看。
    bp_all = dict(board.get("params") or {})
    for kind, src in (("asset", ap), ("video", vp)):
        if not src:
            continue
        cur = dict(bp_all.get(kind) or {})
        if src.get("ratio"):
            cur["ratio"] = src["ratio"]
        if src.get("mp") is not None:
            cur["megapixels"] = src["mp"]
        if src.get("steps") is not None:
            cur["steps"] = src["steps"]
        bp_all[kind] = cur
    board["params"] = bp_all

    G.dbg("面板", f"已写 {project} 下 {DIR_SCRIPT}/{os.path.basename(spath)}、"
                  f"{DIR_PROMPT}/{os.path.basename(pth)}，设定 {st}")


def _ensure_dirs(base: str, names) -> None:
    for name in names:
        os.makedirs(os.path.join(base, name), exist_ok=True)


def ensure_prefix(prompt: str, prefix: str, lang: str = "zh") -> str:
    """前置词幂等前置：换成新前缀时**替换**旧前缀，不是往上叠。

    以前只判断「开头是不是完全等于新前缀」，于是：
    - 面板把资产画幅从 4:3 改成 1:1 → 旧前缀开头那句还是 4:3，判断不等 → 拼上第二份；
    - 面板把中文切成英文 → 中文前缀留在中间，新英文前缀压在最前。
    现在先把开头的「画面比例 X，」/「Aspect ratio X,」和所有已知前缀骨架剥掉，
    再拼当前这一份，所以换画幅、换语言、重复跑都只留一份。

    英文前缀结尾是句号、提示词又直接接英文时，中间要补一个空格，
    否则会变成 `...frame.A young man`。
    """
    body = strip_ratio_head((prompt or "").lstrip())
    if not prefix:
        return body or prompt
    if body.startswith(prefix):        # 已经是当前前缀，别再拼一次
        return body
    for base in prefix_bases():        # 去掉旧语言 / 旧画幅留下的骨架
        if body.startswith(base):
            body = body[len(base):].lstrip(" ，,。")
            break
    if not body:
        return prefix
    sep = ""
    if _ASCII_TAIL.search(prefix[-1]) and _ASCII_TAIL.search(body[0]):
        sep = " "
    return f"{prefix}{sep}{body}"


_ASCII_TAIL = re.compile(r"[A-Za-z0-9,.;:!?)\]]")


# --------------------------------------------------------------------------- #
# 参数
# --------------------------------------------------------------------------- #
def _mp_num(val):
    """`1.5MP` / `1.5` / 1.5 -> 1.5；认不出返回 None。"""
    try:
        return float(str(val).upper().replace("MP", "").strip())
    except (TypeError, ValueError):
        return None


def resolve_params(board: dict, bp: G.Blueprint, kind: str, overrides: dict, comfy: G.Comfy) -> dict:
    names = bp.input_names
    bp_defaults = bp.defaults
    factory = DEFAULTS.get(kind) or {}

    def pick(key_named, factory_key):
        val = bp_defaults.get(key_named) if key_named else None
        return val if val is not None else factory.get(factory_key)

    params = {
        "ratio": pick(names["ratio"], "ratio"),
        "mp": pick(names["mp"], "megapixels"),
        "steps": pick(names["steps"], "steps"),
        "sec": factory.get("sec", 7),
    }
    board_params = (board.get("params") or {}).get(kind) or {}

    # 画幅 / 像素的优先级：命令行 > **本项目面板 settings** > 记忆 > board.params > 蓝图。
    # 面板排得比 board.params 高，是因为 params 是建 board 时写的死值：以前它一落盘就
    # 锁住面板（用户改了 16:9 还按 9:16 跑）。steps 面板没有入口，仍以 board.params 为准。
    st = board.get("settings") or {}
    prefs = board.get("_prefs") or {}
    rk, mk = ("assetRatio", "assetMP") if kind == "asset" else ("videoRatio", "videoMP")
    layers = [
        board_params,
        {"ratio": prefs.get(rk), "megapixels": _mp_num(prefs.get(mk))},
        {"ratio": st.get(rk), "megapixels": _mp_num(st.get(mk))},
        overrides,
    ]
    for src in layers:
        if not src:
            continue
        if src.get("ratio"):
            params["ratio"] = src["ratio"]
        if src.get("megapixels") is not None:
            params["mp"] = src["megapixels"]
        if src.get("mp") is not None:
            params["mp"] = src["mp"]
        if src.get("steps") is not None:
            params["steps"] = int(src["steps"])
        if src.get("size"):
            size = G.parse_size(str(src["size"]))
            if not size:
                raise G.ComfyError(f"尺寸写法看不懂：{src['size']}（要 1280x720 这种）")
            params["ratio"] = G.ratio_from_size(size[0], size[1], comfy.ratios())
            params["mp"] = G.megapixels_from_size(size[0], size[1])
        if src.get("hd") is not None:
            params["hd"] = bool(src["hd"])

    if params["mp"] is None or params["steps"] is None or params["ratio"] is None:
        raise G.ComfyError(f"蓝图 {bp.name} 没暴露完整参数，board.json 里要显式写 ratio/megapixels/steps")
    params["mp"] = round(float(params["mp"]), 2)
    params["steps"] = int(params["steps"])

    options = comfy.ratios()
    if options and params["ratio"] not in options:
        raise G.ComfyError(f"画幅 {params['ratio']!r} 不在 ComfyUI 枚举里，可选：{options}")
    return params


def attach_params(board: dict, comfy: G.Comfy, asset_bp, video_bp, overrides_asset, overrides_video):
    """把实际要用的参数挂到运行时字段上。

    视频蓝图没拿到就**留空**，以前是拿资产蓝图冒充（`video_bp or bp`），结果
    `_video_params` 变成 4:3/1.5MP，再被 `write_project_docs` 写进面板设定，
    把「视频宽高比 / 分辨率」改坏。
    """
    board["_asset_params"] = resolve_params(board, asset_bp, "asset", overrides_asset, comfy)
    board["_video_params"] = (resolve_params(board, video_bp, "video", overrides_video, comfy)
                              if video_bp is not None else {})
    G.dbg("参数", f"资产={board['_asset_params']} 视频={board['_video_params']}")


# --------------------------------------------------------------------------- #
# 落盘
# --------------------------------------------------------------------------- #
def files_in_outputs(outputs: dict) -> dict:
    """{节点 id: [文件信息...]}，把执行结果里的图片/视频挑出来。"""
    found = {}
    for node_id, node_out in (outputs or {}).items():
        items = []
        for value in node_out.values():
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict) and item.get("filename"):
                        items.append(item)
        if items:
            found[str(node_id)] = items
    return found


def grab_file(comfy: G.Comfy, item: dict, dest: str) -> str:
    data = comfy.view_bytes(item["filename"], item.get("subfolder", ""), item.get("type", "output"))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as fh:
        fh.write(data)
    return dest


def settle_file(comfy: G.Comfy, item: dict, dest: str) -> str:
    """把 ComfyUI 刚跑出来的文件归位成项目里的标准名（去掉 `_00001_`）。

    SaveImage / SaveVideo 的 prefix 现在直接带子目录（`<剧名>/资产图/<名字>`），
    文件其实已经落在目标目录里了，只差改个名。所以同目录时用 rename 而不是复制，
    否则项目里会同时留一份 `<名字>_00001_.png` 和一份 `<名字>.png` —— 目录就脏了。
    子目录对不上（老工作流、手动改过 prefix）才走下载，并把源文件删掉。
    """
    dest = os.path.abspath(dest)
    os.makedirs(os.path.dirname(dest), exist_ok=True)

    src = None
    root = comfy.comfy_root()
    if root:
        cand = os.path.join(root, "output", item.get("subfolder") or "", item.get("filename") or "")
        if os.path.isfile(cand):
            src = os.path.abspath(cand)

    if src and os.path.dirname(src) == os.path.dirname(dest):
        os.replace(src, dest)
        return dest

    grab_file(comfy, item, dest)
    if src and os.path.isfile(src):
        try:
            os.remove(src)
        except OSError:
            pass
    return dest


def name_from_filename(filename: str) -> str:
    """`李耀_00001_.png` -> `李耀`；`PT01E01_00001_.mp4` -> `PT01E01`。

    SaveImage / SaveVideo 的文件名固定是 `<prefix>_<5位序号>_.<后缀>`，
    所以文件名前缀就是资产名 / 段落 id —— 认这个比认节点 id 稳得多：
    画布上前端会重新分配节点 id，脚本展开 API 图时编的 id 跟它对不上，
    早先按 API 节点 id 收图，会出现「图真跑出来了但一张都没收到」。
    """
    m = re.match(r"^(.*?)_\d+_\.", filename or "")
    return m.group(1) if m else os.path.splitext(filename or "")[0]


def collect_outputs(comfy: G.Comfy, entries) -> dict:
    """把执行结果按文件名前缀归拢：{名字: 文件信息}。

    entries 可以是单个 history entry，也可以是 {名字: entry} 字典（逐张跑时就是它）。
    """
    if entries is None:
        return {}
    if isinstance(entries, dict):
        items = [e for e in entries.values() if e]
    else:
        items = [entries]
    found = {}
    for entry in items:
        for _node_id, files in files_in_outputs(comfy.outputs_of(entry)).items():
            for item in files:
                key = name_from_filename(item.get("filename") or "")
                if key:
                    found.setdefault(key, item)
    return found


def save_workflow_copy(comfy: G.Comfy, wf: dict, wf_name: str, project: str, stage: str,
                       post=1) -> tuple:
    """写进 ComfyUI 工作流目录（画布列表能打开），同时在项目里留一份。

    ComfyUI 那边按剧名分文件夹：`workflows/sun/<剧名>/<文件名>`（用户 2026-12-06 要求）。
    项目里那份按部分命名：`工作流/Post1资产.json`、`工作流/Post2视频.json`，
    做第 2 部分不会盖掉第 1 部分的工作流。
    """
    text = json.dumps(wf, ensure_ascii=False, indent=1)
    rel = wf_remote(project, wf_name)
    ensure_wf_dir(comfy, rel)
    remote = comfy.write_userdata("workflows", rel, text, overwrite=True)
    local = wf_path(project, stage, post)
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with open(local, "w", encoding="utf-8") as fh:
        fh.write(text)
    G.dbg("落盘", f"工作流 -> ComfyUI workflows/{rel}（{remote}）+ {local}")
    return local


def submit_prompt(comfy, shown: dict, api: dict, label: str = "", fallback: bool = True) -> str:
    """提交任务。优先让**画布前端**提交。

    为什么：HTTP /api/prompt 提交时，图里的节点 id 是脚本展开时自己编的；画布上的节点
    是前端 loadGraphData 后重新分配的。服务端照样跑、图照样出，但前端收到的
    executing / progress / executed 消息里的 node_id 在画布上找不到对应节点，于是
    「当前跑到哪个节点」不高亮、跑完的图也挂不到 SaveImage 节点上 —— 看起来就像没在跑。
    让前端自己 queuePrompt()，id 天然一致，高亮和预览都正常。

    fallback=False 时前端提交失败就直接报错，不回退 HTTP：逐单元串行时回退成 HTTP
    会把整张图（所有单元）一次性提交，顺序又乱了。
    """
    if shown.get("ok"):
        try:
            import show_canvas
            q = show_canvas.queue()
            print(f"已由 ComfyUI 画布提交（节点 {q.get('nodes')} 个，进度会显示在当前标签）")
            return q["prompt_id"]
        except Exception as err:  # noqa: BLE001
            if not fallback:
                raise G.ComfyError(f"{label or '任务'} 画布提交失败：{err}"
                                   f"（ComfyUI 窗口是不是被关了？重新跑一次会复用/重开窗口）")
            print(f"   ! 画布提交失败（{err}），回退 HTTP 接口提交")
    if not fallback:
        raise G.ComfyError(f"{label or '任务'} 没有可用的画布提交通道")
    return comfy.queue_prompt(api)


def unit_list(wf: dict, save_type: str) -> list:
    """画布上的执行单元，顺序 = wf 节点顺序 = 资产列从左到右 / 视频段从上到下。

    一个单元 = 一个 Save 节点 + 它的上游子图实例。逐单元提交时靠这两个 id 切换静音。
    """
    by_lid = {l[0]: l for l in (wf.get("links") or [])}
    types = (save_type,) if isinstance(save_type, str) else tuple(save_type)
    units = []
    for node in wf.get("nodes") or []:
        if node.get("type") not in types:
            continue
        lid = (node.get("inputs") or [{}])[0].get("link")
        link = by_lid.get(lid) if lid is not None else None
        if not link:
            G.dbg("顺序", f"跳过 {node.get('title')}：保存节点没接上游")
            continue
        units.append({"name": node.get("title") or str(node["id"]),
                      "type": node.get("type") or save_type,
                      "save": node["id"], "inst": link[1]})
    return units


def unit_selected(name: str, only: set) -> bool:
    """--only 点名判断：支持精确名、段 id（PT01E03）、或名字里的片段。"""
    if not only:
        return False
    return any(o == name or o in name for o in only)


def run_units(comfy, args, shown: dict, units: list, label: str, order: list = None) -> dict:
    """按 units 顺序逐个提交：一次只激活一个单元，跑完再下一个。

    为什么这么麻烦：一条 prompt 里的多个分支由 ComfyUI 按拓扑自己调度，谁先跑完不受控
    （实测 4 段视频里第 4 段反而第一个出片）。要求「从上到下、从左到右」就只能分次提交。
    画布不重建，只切 mode，所以节点 id 不变、进度高亮照常。

    order 是**画布上全量单元**的名字顺序。跳过已有图时 units 只是子集，
    前端 activate 的下标却要按全量算 —— 否则第 2 张（风水店）会被当成第 2 个单元
    （张子枫）去激活，跑出来的图张冠李戴（2026-12-04 实测踩过）。
    """
    import show_canvas

    name_pos = {n: k for k, n in enumerate(order or [u["name"] for u in units])}
    results = {}
    total = len(units)
    try:
        for i, unit in enumerate(units):
            step = name_pos.get(unit["name"], i)
            print(f"[{i + 1}/{total}] {label}：{unit['name']} 开始（画布第 {step + 1} 个单元）")
            info = show_canvas.activate(units, step)
            G.dbg("顺序", f"激活 {unit['name']}（step={step}），静音其它 {info.get('muted')} 个单元节点")
            try:
                pid = submit_prompt(comfy, shown, None, label=unit["name"], fallback=False)
                entry = comfy.wait(pid, timeout=args.timeout, poll=args.poll, label=unit["name"])
            except G.ComfyError as err:
                print(f"   ✗ {unit['name']} 失败：{err}")
                results[unit["name"]] = None
                continue
            results[unit["name"]] = entry
            print(f"[{i + 1}/{total}] {label}：{unit['name']} 完成")
    finally:
        try:
            back = show_canvas.restore(units)
            G.dbg("顺序", f"画布恢复：{back}")
        except Exception as err:  # noqa: BLE001
            G.dbg("顺序", f"恢复画布失败：{err}")
    return results


def focus_drama_panel(args, title: str) -> bool:
    """建好工作流后把短剧面板的「当前项目」切成这部剧，**不弹面板**（用户 2026-12-05 要求）。

    走后端 `/drama3/api/focus` → send_sync(drama3.open, open=False) → 前端只写
    localStorage（面板开着才就地切项目），**不打开短剧页面**；用户自己点顶部
    「短剧」按钮时按这个项目打开。失败不影响出图，只打一行提示。
    """
    if getattr(args, "no_show", False):
        G.dbg("面板", "指定了 --no-show，跳过面板切换")
        return False
    try:
        import urllib.request
        body = json.dumps({"project": title}).encode("utf-8")
        req = urllib.request.Request(
            args.addr.rstrip("/") + "/drama3/api/focus", data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        G.dbg("面板", f"切到 {title} -> {data}")
        print(f"短剧面板当前项目已切到：{title}（不弹窗，点顶部「短剧」才打开）")
        return bool(data.get("ok"))
    except Exception as err:  # noqa: BLE001
        G.dbg("面板", f"切换失败：{err}")
        print(f"（短剧面板没能切到「{title}」：{err}；可手动在面板里选）")
        return False


def show_on_canvas(args, wf_rel: str, title: str = None) -> dict:
    """把刚写好的工作流铺到 ComfyUI 画布上（新建一个工作流标签直接显示）。

    wf_rel 是 workflows 目录里的相对路径（`sun/<剧名>/xxx.json`），子目录能直接打开。
    失败不致命：工作流已经写进 workflows 目录，用户仍能在左侧列表里点开。
    """
    if getattr(args, "no_show", False):
        G.dbg("画布", "指定了 --no-show，跳过")
        return {}
    wf_name = os.path.basename(wf_rel)
    try:
        import show_canvas
        tab = title or getattr(args, "title", None) or wf_name.replace(".json", "")
        info = show_canvas.show(args.addr, wf_rel, tab)
        view = info.get("view") or {}
        where = "当前标签" if info.get("reused") else "新标签"
        print(f"画布已铺好（{where}）：{wf_name.replace('.json', '')}"
              f"（{info['nodes']} 个节点 / {info['groups']} 个分组，"
              f"缩放 {view.get('scale')}）")
        return info
    except Exception as err:  # noqa: BLE001 —— 显示失败不能拖垮出图
        text = str(err)
        if "没在运行" in text or "没启动" in text:
            print("！ ComfyUI 没在运行，请先启动 ComfyUI（浏览器能打开地址后再跑）")
            print(f"  当前登录地址：{getattr(args, 'addr', 'http://127.0.0.1:8188')}")
        else:
            print(f"（画布自动显示没成功：{text}")
            print(f"  工作流已在 workflows/{wf_rel}，可在 ComfyUI 左侧工作流列表里打开）")
        return {}


# --------------------------------------------------------------------------- #
# 子命令
# --------------------------------------------------------------------------- #
def cmd_probe(args) -> int:
    comfy = G.Comfy(args.addr)
    stats = comfy.ping()
    system = stats.get("system") or {}
    print(f"ComfyUI 在线：{args.addr} 版本 {system.get('comfyui_version')} "
          f"前端要求 {system.get('required_frontend_version')}")
    print(f"服务端目录：{comfy.comfy_root()}")
    # 面板「本剧设定」记忆：风格 / 画幅 / 像素 / 提示词语言。写 board 前照着它，
    # 别自己拍一个默认值（用户 2026-12-05 要求技能读配置时也读这个）。
    prefs = load_user_prefs()
    pst = prefs.get("settings") or {}
    langs = resolve_lang({}, pst)
    print(f"面板设定记忆：风格「{(prefs.get('style') or '')[:24]}」 "
          f"资产 {pst.get('assetRatio', '-')}/{pst.get('assetMP', '-')} "
          f"视频 {pst.get('videoRatio', '-')}/{pst.get('videoMP', '-')}")
    print(f"提示词语言（面板设置）：资产 {LANG_LABEL[langs['asset']]} · "
          f"视频 {LANG_LABEL[langs['video']]}"
          + ("（记忆文件还没有，按默认中文）" if not pst else ""))
    # 建图用哪份蓝图：面板设定优先，没有才用 defaults.json 的兜底名
    print(f"生成蓝图（面板设置）：资产 {pst.get('assetBlueprint') or DEFAULTS.get('assetBlueprint', '-')}"
          f" · 视频 {pst.get('videoBlueprint') or DEFAULTS.get('videoBlueprint', '-')}")
    # 两段式：面板勾了「使用二采」就拆成一采 / 二采两张图，建图前先让 agent 看到
    two = second_conf({"settings": pst})
    print(f"两段式（面板设置）：{'开' if two['use'] else '关'}"
          + (f" · 自动二采={'开' if two['auto'] else '关'}"
             f" · 一采 {two['bp_first']} {two['mp_first']}MP"
             f" · 二采 {two['bp_second']} {two['mp_second']}MP/{two['steps_second']}步"
             f"/强度{two['refine']}" if two["use"] else ""))
    ratios = comfy.ratios()
    print(f"可选画幅：{ratios}")
    try:
        blueprints = G.discover_blueprints(comfy)
    except G.ComfyError as err:
        print(f"读蓝图失败：{err}")
        return 1
    if not blueprints:
        # 第一次用：ComfyUI 里一个自定义蓝图都没有 → 直接把自带的 3 份装进去
        print(f"自定义蓝图：0 个，先装技能自带的 {len(G.list_blueprint_files())} 份…")
        try:
            installed = G.install_blueprints(comfy)
            print(f"已装：{installed}（装到 user/default/subgraphs，页面刷新可见）")
            blueprints = G.discover_blueprints(comfy)
        except G.ComfyError as err:
            print(f"自动装蓝图失败：{err}；手动跑 `blueprints --install`")
            return 0
        if not blueprints:
            print("装完还是读不到蓝图 —— 手动跑 `blueprints --install` 后刷新 ComfyUI")
            return 0
    print(f"自定义蓝图：{len(blueprints)} 个")
    # 标一下面板/兜底选中的是哪两份，省得用户对着名字猜
    want_a = pst.get("assetBlueprint") or DEFAULTS.get("assetBlueprint")
    want_v = pst.get("videoBlueprint") or DEFAULTS.get("videoBlueprint")
    for bp in blueprints:
        info = bp.describe()
        mark = ""
        if want_a and info["name"] == want_a:
            mark += "  ← 资产建图用这份"
        if want_v and info["name"] == want_v:
            mark += "  ← 视频建图用这份"
        if not mark and ((want_a and want_a in info["name"]) or (want_v and want_v in info["name"])):
            mark = "  （面板写的名字和这份不完全一致，脚本会按最接近的选）"
        print(f"  - {info['name']}（{info['nodes']} 节点，来自 {info['source']}）"
              f" 提示词口={info['prompt_input']} 画幅={info['ratio']} "
              f"像素={info['megapixels']} 步数={info['steps']}{mark}")
    # 面板设定要用的蓝图在不在这台 ComfyUI 里：缺了提前说，别等建图时才报错
    names = [bp.name for bp in blueprints]
    norm = lambda s: "".join(str(s).split()).lower()  # noqa: E731
    if two["use"]:
        for label, want in (("一采", two["bp_first"]), ("二采", two["bp_second"])):
            hit = any(norm(want) == norm(n) or norm(want) in norm(n) or norm(n) in norm(want)
                      for n in names)
            if not hit:
                print(f"  ⚠ 两段式的{label}蓝图「{want}」这台 ComfyUI 里没有；"
                      f"跑 videos 会自动补装技能自带的 {len(G.list_blueprint_files())} 份")
    for label, want in (("资产", want_a), ("视频", want_v)):
        if not want:
            continue
        hit = any(norm(want) == norm(n) or norm(want) in norm(n) or norm(n) in norm(want)
                  for n in names)
        if not hit:
            print(f"  ⚠ 面板设置的{label}蓝图「{want}」这台 ComfyUI 里没有；"
                  f"跑 assets / videos 会自动补装技能自带的 {len(G.list_blueprint_files())} 份")
    return 0


def cmd_blueprints(args) -> int:
    comfy = G.Comfy(args.addr)
    comfy.ping()
    if args.install:
        installed = G.install_blueprints(comfy)
        if installed:
            print(f"已装蓝图：{installed}（ComfyUI 页面刷新一下才能在「子图蓝图」里看到）")
        else:
            print("三份自带蓝图都已在 ComfyUI 里，没重复装")
    blueprints = G.discover_blueprints(comfy)
    for bp in blueprints:
        print(f"- {bp.name}: {json.dumps(bp.describe(), ensure_ascii=False)}")
    return 0


def blueprint_hint(board: dict, want: str, args) -> tuple:
    """用哪份蓝图：命令行 > 短剧面板「本剧设定」> 全局记忆 > defaults.json。

    返回 (名字, 来源说明)，名字空 = 没指定，退回「名字带生图默认/视频默认」那套。
    """
    key = "assetBlueprint" if want == "asset" else "videoBlueprint"
    cmd = args.asset_blueprint if want == "asset" else args.video_blueprint
    if cmd:
        return cmd.strip(), "命令行"
    st = board.get("settings") if isinstance(board, dict) else None
    if isinstance(st, dict) and isinstance(st.get(key), str) and st[key].strip():
        return st[key].strip(), "短剧面板"
    pst = load_user_prefs().get("settings") or {}
    if isinstance(pst.get(key), str) and pst[key].strip():
        return pst[key].strip(), "面板记忆"
    d = DEFAULTS.get(key)
    if isinstance(d, str) and d.strip():
        return d.strip(), "defaults.json"
    return "", "名字关键词"


def _prepare(comfy: G.Comfy, args, want: str, board: dict = None,
             hint_override: str = None, loose_override: str = None):
    """探活 -> 蓝图 -> 选中资产/视频蓝图（缺了就自动装一次）。

    hint_override / loose_override 给两段式用：直接点名「MinimaxH3star7一采」，
    不走面板的 videoBlueprint（那个是单段式那份）。
    """
    comfy.ping()
    blueprints = G.discover_blueprints(comfy)
    keyword = "生图默认" if want == "asset" else "视频默认"
    loose = "生图" if want == "asset" else "视频"
    hint, src = blueprint_hint(board or {}, want, args)
    if hint_override:
        hint, src = hint_override.strip(), "二采设置"
        loose = loose_override or loose
        keyword = loose
    n_bp = len(G.list_blueprint_files()) if hasattr(G, "list_blueprint_files") else 5
    if not blueprints and args.auto_install:
        print(f"ComfyUI 里没有自定义蓝图，先装技能自带的 {n_bp} 份…")
        G.install_blueprints(comfy)
        blueprints = G.discover_blueprints(comfy)
    if hint:
        G.dbg("蓝图", f"{'资产' if want == 'asset' else '视频'}蓝图来自{src}：{hint}")
        try:
            return G.pick_blueprint(blueprints, loose, hint)
        except G.ComfyError:
            # 面板/记忆里写着「MossImage生图默认」，但这台 ComfyUI 里还没有这份蓝图
            # （常见：机器上已有别的蓝图，所以「一个蓝图都没有」那条装不上）：
            # 补装技能自带的 3 份再选一次，保证第一次运行不会卡在缺蓝图。
            if not args.auto_install:
                raise
            print(f"没有名为「{hint}」的蓝图，先装技能自带的 {n_bp} 份再试…")
            G.install_blueprints(comfy)
            blueprints = G.discover_blueprints(comfy)
            return G.pick_blueprint(blueprints, loose, hint)
    hits = [b for b in blueprints if keyword in b.name] or [b for b in blueprints if loose in b.name]
    if not hits and args.auto_install:
        print(f"ComfyUI 里没有名字对得上的蓝图，先装技能自带的 {n_bp} 份…")
        G.install_blueprints(comfy)
        blueprints = G.discover_blueprints(comfy)
        hits = [b for b in blueprints if keyword in b.name] or [b for b in blueprints if loose in b.name]
    if not hits:
        raise G.ComfyError(f"没有名字带「{keyword}」的蓝图；用 `blueprints --install` 装自带蓝图，"
                           f"或在短剧面板「本剧设定」里填一个现有蓝图名"
                           f"（现有：{[b.name for b in blueprints]}）")
    return G.pick_blueprint(hits, loose, None)


def save_both(args_board: str, project: str, board: dict) -> None:
    """把归一后的 board 写回两处：`--board` 那份，和项目里这一部分的 board。

    `--board` 常在项目外（工作区里那本草稿），项目里那份才是面板读的；
    按部分分开写（`剧本/Post2board.json`），不会覆盖别的部分。
    """
    save_board(args_board, board)
    post = post_no(board.get("post")) or 1
    _ensure_post_dirs(project)
    proj = board_path(project, post)
    if os.path.abspath(proj) != os.path.abspath(args_board):
        save_board(proj, board)


def auto_flag(board: dict, stage: str) -> bool:
    """读短剧面板上的「自动生成资产 / 自动生成视频」。没写就是 False（默认不勾）。"""
    au = board.get("auto") or {}
    return bool(au.get(stage))


def apply_saved_auto(board: dict, project: str = "") -> dict:
    """把「用户上次设定的自动开关」应用到本次 board。

    用户 2026-12-05 明确要求：**偏好只认全局文件 `<output>/_短剧设定.json`，
    绝不翻任何旧项目的 board.json**。面板勾开关时会把 auto 一并写进那个全局文件
    （后端 save_prefs），这里只读它。

    用户 2026-12-05 的诉求是「上次怎么设的，新项目就该记住」，所以全局上次设定优先；
    全局没写过这一项时才退回本项目 board 的值，都没有才是 False。
    面板勾选开关时会同步写全局（后端 save_prefs），所以全局就是偏好唯一真源。
    """
    local = board.get("auto") if isinstance(board.get("auto"), dict) else {}
    prefs_auto = (load_user_prefs().get("auto") or {})
    out = {}
    for k in ("asset", "video"):
        if k in prefs_auto:
            out[k] = bool(prefs_auto.get(k))
        elif k in local:
            out[k] = bool(local[k])
        else:
            out[k] = False
    board["auto"] = out
    G.dbg("自动", f"开关资产={out['asset']} 视频={out['video']} "
                  f"来源={'全局上次设定' if prefs_auto else '本项目'}")
    return board

# 旧名字保留一个别名，兼容可能存在的外部调用；行为已是「只读全局」。
def inherit_project_flags(board: dict, project: str = "") -> dict:
    return apply_saved_auto(board, project)


def settle_from_output(comfy, title: str, subdir: str, names, dest_dir: str,
                       min_size: int = 50000) -> dict:
    """把 ComfyUI 直接吐在 `output/<剧名>/<subdir>/` 里的成品收进项目目录。

    为什么需要：面板「自动」没勾时，技能建完工作流就停，**用户自己在画布上点运行**。
    那条路出来的文件名是 `<名字>_00001_.png`，躺在 ComfyUI 自己的 output 里；
    技能继续时必须先把它们改名收进 `资产图/<名字>.png`，否则会当成"没生成"重跑一遍。

    返回 {名字: 项目里的绝对路径}。
    """
    root = comfy.comfy_root()
    if not root:
        G.dbg("收集", "拿不到 ComfyUI 根目录，跳过")
        return {}
    src = os.path.join(root, "output", title, subdir)
    if not os.path.isdir(src):
        G.dbg("收集", f"{src} 不存在，跳过")
        return {}
    exts = (".png", ".jpg", ".jpeg", ".webp", ".mp4", ".webm", ".mov")
    try:
        files = os.listdir(src)
    except OSError:
        return {}

    got = {}
    # 两段式：二采成片存成 <段id>_二采.mp4，一采预览是 _一采.mp4（不算成片）。
    # 只收视频时把 _二采 也当目标名；资产图不涉及。
    name_stems = ((n, f"{n}_二采") if subdir == "视频" else (n,) for n in names)
    for name, stems in zip(names, name_stems):
        # 项目里已经有成品就不再动它
        have = None
        for stem in stems:
            for ext in exts:
                d = os.path.join(dest_dir, f"{stem}{ext}")
                if os.path.isfile(d) and os.path.getsize(d) >= min_size:
                    have = d
                    break
            if have:
                break
        if have:
            got[name] = have
            continue

        best, best_t = None, -1.0
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in exts or not stem.startswith(name + "_"):
                continue
            if not stem[len(name) + 1:].isdigit():
                continue
            fp = os.path.join(src, f)
            try:
                if os.path.getsize(fp) < min_size:
                    continue
                t = os.path.getmtime(fp)
            except OSError:
                continue
            if t > best_t:
                best, best_t = fp, t
        if not best:
            continue

        dest = os.path.join(dest_dir, name + os.path.splitext(best)[1].lower())
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        try:
            os.replace(best, dest)          # 同盘改名，不复制
        except OSError:
            import shutil
            shutil.copy2(best, dest)
            try:
                os.remove(best)
            except OSError:
                pass
        got[name] = dest
        G.dbg("收集", f"{os.path.basename(best)} -> {dest}")
    return got


def report_collect(comfy, board, project: str, stage: str) -> int:
    """`--collect`：只收用户自己跑出来的成品，不建图、不提交、不碰画布。"""
    if stage == "assets":
        names = [a["name"] for a in board["assets"]]
        subdir, dest, exts_min = "资产图", os.path.join(project, "资产图"), 50000
    else:
        names = [s.get("id") for s in (board.get("segments") or [])]
        subdir, dest, exts_min = "视频", os.path.join(project, "视频"), 20000
    got = settle_from_output(comfy, board["title"], subdir, names, dest, exts_min)
    missing = [n for n in names if n not in got]
    print(f"== 收集{('资产图' if stage == 'assets' else '视频')} ==")
    print(json.dumps({
        "ok": not missing, "stage": stage, "project": project,
        "collected": [{"name": n, "path": p} for n, p in got.items()],
        "missing": missing,
    }, ensure_ascii=False, indent=1))
    return 0 if not missing else 2


def print_gate(board, stage: str, wf_rel: str, count: int, project: str) -> int:
    """自动开关没勾：工作流建好就停，把决定权交给用户。"""
    label = "资产" if stage == "assets" else "视频"
    print(f"== 工作流建好了，等你审核{label}提示词 ==")
    print(json.dumps({
        "ok": True, "stage": stage, "waiting": True, "auto": False,
        "project": project, "count": count,
        "workflow": wf_rel.replace(".json", ""),
        "next": f"用户说继续后再跑：{stage} --board <board.json> --run-only"
                f"（他要是已经在画布上点过运行，这一步会先把成品收进来，只补缺的）",
    }, ensure_ascii=False, indent=1))
    return 0


def cmd_assets(args) -> int:
    t0 = time.time()
    comfy = G.Comfy(args.addr)
    board = load_board(args.board)
    project = project_dir(board, comfy)
    _ensure_dirs(project, ["资产图", "工作流"])
    if getattr(args, "collect", False):
        return report_collect(comfy, board, project, "assets")
    # 老项目先按新结构整理（根下 board.json -> 剧本/Post1board.json，旧文件有备份）
    migrate_project(project)
    board = inherit_project_flags(board, project)
    # 部分号：命令行 --post > board 里写的 post > --board 文件名里的 PostN > 第 1 部分
    post = post_no(getattr(args, "post", "") or board.get("post")
                   or os.path.basename(args.board) or "") or 1
    board["post"] = post
    target_board = board_path(project, post)
    if not os.path.isfile(os.path.abspath(args.board)):
        # --board 指的老 board.json 刚被迁移搬进 剧本/ 了，别再往根目录写一份回去
        G.dbg("迁移", f"--board 已随迁移搬走，改写 {target_board}")
        args.board = target_board
    G.dbg("部分", f"Post{post} -> {os.path.relpath(target_board, project)}")
    # --board 指的就是这一部分的项目 board 时不能再合并：那就等于把这份 board 和自己合并，
    # 段落会整批复制成「下一部分」（2026-12-04 实测踩过，16 段）。
    same_file = os.path.abspath(args.board) == os.path.abspath(target_board)
    if not getattr(args, "fresh", False) and not same_file:
        board = merge_into_project(board, project, post)
    else:
        normalize_segment_ids(board, project, start_ep=post)

    bp = _prepare(comfy, args, "asset", board)
    print(f"资产蓝图：{bp.name}（{len(bp.sg.get('nodes') or [])} 节点）")

    video_bp = None
    if not args.skip_video_bp:
        try:
            video_bp = _prepare(comfy, args, "video", board)
        except G.ComfyError as err:
            G.dbg("蓝图", f"视频蓝图暂不可用：{err}")
    overrides_video = {"ratio": args.video_ratio, "mp": args.video_mp,
                       "steps": args.video_steps, "size": args.video_size}
    # 视频蓝图没拿到就传 None：不许拿资产蓝图冒充（会把视频设定算成 4:3/1.5MP）
    attach_params(board, comfy, bp, video_bp,
                  {"ratio": args.asset_ratio, "mp": args.asset_mp,
                   "steps": args.asset_steps, "size": args.asset_size},
                  overrides_video)
    params = board["_asset_params"]

    alang = board_lang(board).get("asset", "zh")
    # 前置词里的「画面比例」跟着实际画幅走（面板把资产画幅改成 1:1 时不能还写 4:3）
    d_prefix, d_scope = asset_prefix(alang, params.get("ratio"))
    # board 里显式写了 personPrefix / scopePrefix 就听 board 的，**空字符串 = 不要前缀**
    # （瓦岗传奇3 的人物图是单人全身像，硬拼「拼接构图」会把提示词改成另一种画面）
    if "personPrefix" in board:
        prefix = (board.get("personPrefix") or "").strip()
    else:
        prefix = d_prefix.strip()
    if isinstance(board.get("scopePrefix"), dict):
        scope = dict(board["scopePrefix"])
    else:
        scope = dict(d_scope)
    for asset in board["assets"]:
        # 三种前缀都必须幂等：assets 跑第二遍时不能再拼一次（换画幅/换语言时替换旧前缀）
        if asset["kind"] == "character":
            asset["prompt"] = ensure_prefix(asset["prompt"], prefix, alang)
        elif scope.get(asset["kind"]):
            asset["prompt"] = ensure_prefix(asset["prompt"], scope[asset["kind"]], alang)
    print(f"参数：画幅={params['ratio']} 像素={params['mp']}MP 步数={params['steps']} "
          f"资产提示词={LANG_LABEL.get(alang, alang)}")

    # 没有任何段落 refs 引用的资产 = 白生一张图（永远不会进视频）
    if board.get("segments"):
        used = set()
        for seg in board["segments"]:
            used.update(seg.get("refs") or [])
        idle = [a["name"] for a in board["assets"] if a["id"] not in used]
        if idle:
            print(f"！这些资产没有任何段落引用，生成了也用不上：{'、'.join(idle)}"
                  f"（要么删掉，要么给相关段落补 refs）")
    write_project_docs(project, board)
    save_both(args.board, project, board)

    wf_name = f"{board['title']}_Post{post}资产生成.json"
    wf_rel = wf_remote(project, wf_name)
    if args.run_only:
        text = read_workflow(comfy, project, wf_name, "资产", post)
        if text is None:
            raise G.ComfyError(f"找不到已建好的 {wf_rel}，先不带 --run-only 跑一次")
        wf = json.loads(text)
    else:
        wf = G.build_asset_workflow(bp, board["title"], board["assets"], params, DEFAULTS["layout"])
        save_workflow_copy(comfy, wf, wf_name, project, "资产", post)

    oi = comfy.object_info()
    api, node_map = G.expand_workflow(wf, return_map=True)
    G.prune_unknown_inputs(api, oi)
    errors = G.validate_api(api, oi)
    if errors:
        for e in errors[:15]:
            print(f"   ✗ {e}")
        raise G.ComfyError(f"API 图校验不过（{len(errors)} 处），不提交")

    units = unit_list(wf, "SaveImage")
    save_api = {u["name"]: node_map[u["save"]] for u in units}
    G.dbg("校验", f"API 节点 {len(api)} 个，执行单元 {len(units)} 个，顺序："
                  + " → ".join(u["name"] for u in units))
    shown = show_on_canvas(args, wf_rel)
    focus_drama_panel(args, board["title"] or board["name"])
    if shown.get("client_id"):
        # 用画布那个前端自己的 client_id 提交：任务才会算在「当前标签」头上，
        # 不然 ComfyUI 会提示「Running... in another tab」，进度条也不在当前标签走。
        comfy.client_id = shown["client_id"]
        G.dbg("画布", f"沿用前端 client_id={comfy.client_id}")

    if args.dry:
        print(json.dumps({"ok": True, "stage": "assets", "dry": True,
                          "workflow": wf_path(project, "资产", post),
                          "api_nodes": len(api), "assets": len(board["assets"])}, ensure_ascii=False))
        return 0

    # 自动开关没勾 → 建完就停，等用户看提示词（用户 2026-12-04 的新流程）。
    # 想跳过这个闸门直接跑，用 --run-only。
    if not auto_flag(board, "asset") and not args.run_only:
        return print_gate(board, "assets", wf_rel, len(board["assets"]), project)

    # 用户可能在画布上自己点过运行 —— 先把 output 里已有的收进来，别重跑
    got = settle_from_output(comfy, board["title"], "资产图",
                             [u["name"] for u in units], os.path.join(project, "资产图"))
    if got:
        print(f"收到 {len(got)} 张已经跑出来的图（画布上手动跑的）：{'、'.join(got)}")

    # 项目里已经有这张图就跳过（技能被中断后接着跑，不用把前面几张重新烧一遍）。
    # 想全部重跑加 --force；只想重做点名那几张加 --only 名字1,名字2。
    # 这一段必须在 --batch 判断**之前**算：以前 batch 分支直接提交整张图，
    # 已有的图会被一起重烧。
    only = {x.strip() for x in (getattr(args, "only", "") or "").split(",") if x.strip()}
    pending, reuse = [], {}
    for u in units:
        base = os.path.join(project, "资产图", u["name"])
        has = any(os.path.isfile(base + ext) and os.path.getsize(base + ext) > 50000
                  for ext in (".png", ".jpg", ".jpeg", ".webp"))
        if has and not args.force and not unit_selected(u["name"], only):
            reuse[u["name"]] = {"local": base + ".png" if os.path.isfile(base + ".png")
                                else base + ".jpg"}
            continue
        pending.append(u)
    if reuse:
        print(f"已有 {len(reuse)} 张资产图，跳过：{'、'.join(reuse)}（要重跑加 --force）")

    batch = bool(args.batch)
    if batch and reuse:
        print("（整批提交会连已有的图一起重跑，这次改成逐张只补缺的）")
        batch = False

    by_asset = {}
    if pending:
        if batch:
            print(f"提交资产工作流：{len(units)} 张图（整批提交，按 ComfyUI 调度跑）…")
            prompt_id = submit_prompt(comfy, shown, api)
            print(f"prompt_id={prompt_id}")
            entry = comfy.wait(prompt_id, timeout=args.timeout, poll=args.poll, label="资产图")
            by_asset = collect_outputs(comfy, entry)
        else:
            print(f"开始逐张生成：{len(pending)} 张（从左到右、每列从上到下）…")
            entries = run_units(comfy, args, shown, pending, "资产图",
                                order=[u["name"] for u in units])
            by_asset = collect_outputs(comfy, entries)
    by_asset.update(reuse)
    results = []
    for asset in board["assets"]:
        item = by_asset.get(asset["name"])
        if not item:
            print(f"   ! {asset['name']} 没有出图")
            continue
        if item.get("local"):
            print(f"   = {asset['name']} 已有图，跳过")
            results.append({"asset": asset["name"], "id": asset["id"], "kind": asset["kind"],
                            "path": item["local"], "comfy": "（已有）"})
            continue
        dest = os.path.join(project, "资产图", f"{asset['name']}{os.path.splitext(item['filename'])[1]}")
        settle_file(comfy, item, dest)
        results.append({"asset": asset["name"], "id": asset["id"], "kind": asset["kind"],
                        "path": dest, "comfy": f"{item.get('subfolder', '')}/{item['filename']}".strip("/")})
        print(f"   ✓ {asset['name']} -> {dest}")

    summary = {"ok": len(results) == len(board["assets"]), "stage": "assets",
               "project": project, "count": len(results), "images": results,
               "seconds": round(time.time() - t0, 1)}
    print("== 资产图完成 ==")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary["ok"] else 2


# --------------------------------------------------------------------------- #
# 两段式视频：一采只存 latent，全部跑完再批量二采
#
# 面板「二采设置」决定走不走这条路：
#   使用二采 = true  → 视频阶段拆成两张工作流（<剧名>_PostN一采 / _PostN二采）
#   自动二采 = true  → 一采全部跑完自动接着跑二采
#   自动二采 = false → 一采跑完停下，用户说继续才跑 `videos --stage second`
# --------------------------------------------------------------------------- #
SECOND_DEFAULTS = {
    "useSecondPass": False,
    "autoSecondPass": False,
    "firstPassBlueprint": "MinimaxH3star7一采",
    "secondPassBlueprint": "MinimaxH3star7二采",
    "firstPassMP": 0.4,
    "secondPassMP": 0.8,
    "secondPassSteps": 2,
    "refineStrength": 0.3,
}


def _as_bool(val, dflt=False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "on", "yes", "y")
    return dflt


def second_conf(board: dict) -> dict:
    """读面板「二采设置」。

    优先级跟画幅 / 语言一致：**本项目 board.settings > 全局记忆 > 内置默认**，
    这样用户在新项目里没写过这几项时，也照他上次在面板上勾的那套走。
    面板存的是 bool / 数字，手改 board 可能是字符串，两种都认。
    """
    st = dict(board.get("settings") or {})
    prefs = board.get("_prefs")
    if not isinstance(prefs, dict) or not prefs:
        prefs = load_user_prefs().get("settings") or {}

    def raw(key):
        val = st.get(key)
        if val is None or (isinstance(val, str) and not val.strip()):
            val = prefs.get(key)
        return SECOND_DEFAULTS[key] if val is None else val

    def num(key):
        try:
            return float(raw(key))
        except (TypeError, ValueError):
            return float(SECOND_DEFAULTS[key])

    def name(key):
        val = raw(key)
        return val.strip() if isinstance(val, str) and val.strip() else SECOND_DEFAULTS[key]

    return {
        "use": _as_bool(raw("useSecondPass"), SECOND_DEFAULTS["useSecondPass"]),
        "auto": _as_bool(raw("autoSecondPass"), SECOND_DEFAULTS["autoSecondPass"]),
        "bp_first": name("firstPassBlueprint"),
        "bp_second": name("secondPassBlueprint"),
        "mp_first": num("firstPassMP"),
        "mp_second": num("secondPassMP"),
        "steps_second": max(1, int(round(num("secondPassSteps")))),
        "refine": num("refineStrength"),
    }


def latent_file(project: str, sid: str) -> str:
    """一采 latent 文件：`output/<剧名>/latent/<段id>.avlatent`。"""
    return os.path.join(project, "latent", f"{sid}.avlatent")


def latent_ready(project: str, sid: str) -> bool:
    path = latent_file(project, sid)
    return os.path.isfile(path) and os.path.getsize(path) > 1024


def video_ready(project: str, sid: str) -> bool:
    # 两段式二采保存名带 _二采（一采存的是 <sid>_一采.mp4，不能算成片）；
    # 同时认老的 <sid>.mp4，单段式和旧项目不受影响。
    for ext in (".mp4", ".webm", ".mov"):
        for stem in (f"{sid}_二采", sid):
            path = os.path.join(project, "视频", f"{stem}{ext}")
            if os.path.isfile(path) and os.path.getsize(path) > 20000:
                return True
    return False


def print_second_gate(board, project: str, post: int, wf_rel: str, done: int, total: int) -> int:
    """一采全部跑完、但没勾「自动二采」：停下来等用户说继续。"""
    print("== 一采全部跑完，等你决定要不要二采 ==")
    print(json.dumps({
        "ok": True, "stage": "second", "waiting": True, "pass": "first",
        "project": project, "post": f"Post{post}",
        "latent": os.path.join(project, "latent"),
        "done": done, "total": total,
        "workflow": wf_rel,
        "next": "用户说继续二采后再跑：videos --board <board.json> --stage second"
                "（只跑二采：读 latent → 放大 → 出片；勾了「自动二采」的话这一步会自动做）",
    }, ensure_ascii=False, indent=1))
    return 0


def _video_assets(board: dict, project: str) -> tuple:
    """视频/二采都要的资产图检查：返回 (assets_by_id, image_names)，缺图直接报错。"""
    assets_by_id = {a["id"]: a for a in board["assets"]}
    image_names, missing = {}, []
    for asset in board["assets"]:
        hit = ""
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = os.path.join(project, "资产图", f"{asset['name']}{ext}")
            if os.path.isfile(cand) and os.path.getsize(cand) > 1000:
                hit = cand
                break
        if not hit:
            missing.append(asset["name"])
            continue
        image_names[asset["id"]] = os.path.basename(hit)
    if missing:
        raise G.ComfyError(f"项目文件夹里缺资产图：{missing}（先跑 assets 出图）")
    return assets_by_id, image_names


def _videos_prelude(args, comfy):
    """两段式共用的开头：读 board、定项目/部分、迁移、合并。"""
    board = load_board(args.board)
    project = project_dir(board, comfy)
    if not board.get("segments"):
        raise G.ComfyError("board.json 里没有 segments，先写视频提示词")
    missing = [s.get("id") or f"第{i + 1}段"
               for i, s in enumerate(board["segments"]) if not (s.get("prompt") or "").strip()]
    if missing:
        raise G.ComfyError(f"这些段落还没写视频提示词：{', '.join(missing)}"
                           f" —— 先把每段的 prompt 补进 board.json 再跑")
    _ensure_dirs(project, ["视频", "工作流", "latent"])
    migrate_project(project)
    board = inherit_project_flags(board, project)
    post = post_no(getattr(args, "post", "") or board.get("post")
                   or os.path.basename(args.board) or "") or 1
    board["post"] = post
    target_board = board_path(project, post)
    if not os.path.isfile(os.path.abspath(args.board)):
        G.dbg("迁移", f"--board 已随迁移搬走，改写 {target_board}")
        args.board = target_board
    same_file = os.path.abspath(args.board) == os.path.abspath(target_board)
    if not getattr(args, "fresh", False) and not same_file:
        board = merge_into_project(board, project, post)
    else:
        normalize_segment_ids(board, project, start_ep=post)
    return board, project, post


def _stage_segments(board: dict, args, stage: str, project: str) -> list:
    """本次要跑哪些段：--only 点名优先，其余按「这一阶段已完成的跳过」。"""
    only = {x.strip() for x in (getattr(args, "only", "") or "").split(",") if x.strip()}
    done_fn = latent_ready if stage == "first" else video_ready
    todo, done = [], []
    for seg in board["segments"]:
        sid = seg.get("id") or ""
        if only:
            hit_only = unit_selected(sid, only) or unit_selected(seg.get("title") or "", only)
            (todo if hit_only else done).append(seg)
            continue
        if not getattr(args, "force", False) and done_fn(project, sid):
            done.append(seg)
        else:
            todo.append(seg)
    if done and not only:
        what = "一采 latent" if stage == "first" else "视频"
        print(f"已有 {len(done)} 段{what}，跳过：{'、'.join(s.get('id') or '?' for s in done)}"
              f"（要重跑加 --force）")
    return todo


def _run_stage_workflow(args, comfy, board, project, post, segments, params,
                        bp, stage: str, bp_other=None, params_other=None) -> int:
    """建（或读）一张「一采+二采同画布」工作流，静音另一半后整批提交。

    stage = first / second。两采共用一个工作流文件、一个画布标签：
    建图时按全量段建齐（保证画布上两采节点完整），跑的时候只激活当前阶段。
    """
    title = board["title"]
    label = "一采" if stage == "first" else "二采"
    assets_by_id, image_names = _video_assets(board, project)

    wf_name = f"{title}_Post{post}两段式.json"
    wf_rel = wf_remote(project, wf_name)

    def build_canvas():
        # 先把旧版「一采 / 二采 各一张」的工作流清掉，画布列表里只剩这一张两段式
        drop_legacy_split_workflows(comfy, title, project, post)
        w = G.build_two_pass_workflow(bp, title, board["segments"], assets_by_id,
                                      params, image_names, DEFAULTS["layout"], "both",
                                      bp2=bp_other, params2=params_other)
        save_workflow_copy(comfy, w, wf_name, project, "两段式", post)
        G.dbg("画布", f"合并画布已建：一采+二采同图 -> {wf_rel}")
        return w

    def set_modes(w):
        # 按本次阶段定 mode：展开成 API 图时 mode=2 的节点会被跳过，
        # 保证 fallback 到 HTTP 提交时也只跑当前阶段（不会一采二采一起跑）。
        for n in w.get("nodes") or []:
            t = n.get("title") or ""
            if "一采" not in t and "二采" not in t:
                continue
            n["mode"] = 0 if label in t else 2

    def expand(w):
        oi = comfy.object_info()
        a, m = G.expand_workflow(w, return_map=True)
        G.prune_unknown_inputs(a, oi)
        return a, m, oi

    def stage_saves(a) -> list:
        """当前阶段真正的输出节点：DramaSaveVideo 且名字以 _一采 / _二采 结尾。"""
        out = []
        for v in a.values():
            if v.get("class_type") != "DramaSaveVideo":
                continue
            nm = str((v.get("inputs") or {}).get("name") or "")
            if nm.endswith("_" + label):
                out.append(nm)
        return out

    if args.run_only:
        text = read_workflow(comfy, project, wf_name, "两段式", post)
        if text is None:
            raise G.ComfyError(f"找不到已建好的 {wf_rel}，先不带 --run-only 跑一次")
        wf = json.loads(text)
    else:
        wf = build_canvas()

    set_modes(wf)
    api, node_map, oi = expand(wf)

    # 输出自检：当前阶段在画布上必须真的有「保存」节点。
    # 缺了的话，不管走画布提交还是 HTTP 提交，ComfyUI 只会回一句「无输出节点」
    # （Prompt has no outputs），任务根本不进队列 —— 老版本建的两段式 JSON 里
    # 二采列没有保存节点，就是这个症状。
    if not stage_saves(api):
        if not args.run_only:
            raise G.ComfyError(f"{label} 画布上没有保存节点（{wf_rel}），"
                               f"删掉这个文件后重跑一次建图")
        print(f"！ {wf_rel} 里没有 {label} 的保存节点（老版本建的画布），按当前蓝图重建一份")
        wf = build_canvas()
        set_modes(wf)
        api, node_map, oi = expand(wf)
        if not stage_saves(api):
            raise G.ComfyError(f"重建后 {label} 仍然没有保存节点，"
                               f"检查蓝图 {bp.name} 的输出口是不是 VIDEO")
    G.dbg("输出", f"{label} 保存节点 {stage_saves(api)}")

    errors = G.validate_api(api, oi)
    if errors:
        for err in errors[:15]:
            print(f"   ✗ {err}")
        raise G.ComfyError(f"{label} API 图校验不过（{len(errors)} 处），不提交")

    shown = show_on_canvas(args, wf_rel)
    focus_drama_panel(args, title)

    if args.dry:
        print(json.dumps({"ok": True, "stage": f"videos.{stage}", "dry": True,
                          "workflow": wf_path(project, "两段式", post),
                          "api_nodes": len(api), "segments": len(segments),
                          "latent": [G.latent_rel(title, s.get("id")) for s in segments]},
                         ensure_ascii=False))
        return 0

    # 一采也有「建好就停」：勾了自动生成视频才直接跑（跟单段式一致）
    if not auto_flag(board, "video") and not args.run_only and stage == "first":
        return print_gate(board, "videos", wf_rel, len(segments), project)

    # 画布前端同步切阶段：前端 queuePrompt 按 mode 提交，必须与 API 图一致。
    import show_canvas
    switched = True
    try:
        sw = show_canvas.stage(label)
        G.dbg("阶段", f"画布切到 {label}：激活 {sw.get('on')} / 静音 {sw.get('off')} 个节点")
    except Exception as err:  # noqa: BLE001
        # 切不动就别让画布提交：画布上可能还停在另一采，queuePrompt 会把错的阶段跑起来
        switched = False
        print(f"！ 画布切到「{label}」失败（{err}），改由后台接口提交，只在后台跑{label}")

    if shown.get("client_id"):
        comfy.client_id = shown["client_id"]

    print(f"{label}开始：{len(segments)} 段（整批提交，跑完再统一收）…")
    try:
        prompt_id = submit_prompt(comfy, shown if switched else {}, api)
        print(f"prompt_id={prompt_id}")
        comfy.wait(prompt_id, timeout=args.timeout, poll=args.poll, label=label)
    finally:
        # 跑完（成功、失败、被打断都一样）把画布静音状态复位默认：一采开 / 二采静音。
        # 不复位的话画布会停在本次阶段上：用户自己点运行要么把刚跑完的那一采重跑一遍，
        # 要么整图输出节点全静音 → 报「工作流未包含任何输出节点」。
        if switched:
            try:
                show_canvas.restore()
                print("   画布已复位：一采激活、二采静音（直接点运行会跑一采）")
            except Exception as err:  # noqa: BLE001 —— 复位失败不影响本次结果
                G.dbg("阶段", f"画布复位失败：{err}")

    miss = []
    for seg in segments:
        sid = seg.get("id") or ""
        if stage == "first" and not latent_ready(project, sid):
            miss.append(sid)
        if stage == "second" and not video_ready(project, sid):
            miss.append(sid)
    if miss:
        raise G.ComfyError(f"{label}跑完了但这些段没落盘：{', '.join(miss)}"
                           f"（一采看 latent/<段id>.avlatent，二采看 视频/<段id>_二采.mp4）")
    for seg in segments:
        sid = seg.get("id") or ""
        if stage == "first":
            print(f"   ✓ {sid} -> latent/{sid}.avlatent + 视频/{sid}_一采.mp4")
        else:
            print(f"   ✓ {sid} -> 视频/{sid}_二采.mp4")
    return 0

def cmd_videos_two_pass(args) -> int:
    """两段式：一采全部跑完 → （自动 / 等用户说继续）批量二采。"""
    t0 = time.time()
    comfy = G.Comfy(args.addr)
    board, project, post = _videos_prelude(args, comfy)
    if getattr(args, "collect", False):
        return report_collect(comfy, board, project, "videos")
    conf = second_conf(board)
    stage = (getattr(args, "stage", "") or "auto").strip().lower()
    title = board["title"]
    print(f"两段式：使用二采，本次阶段={stage}，"
          f"一采={conf['bp_first']} {conf['mp_first']}MP，"
          f"二采={conf['bp_second']} {conf['mp_second']}MP / {conf['steps_second']} 步 / "
          f"强度 {conf['refine']}")

    asset_bp = _prepare(comfy, args, "asset", board)
    attach_params(board, comfy, asset_bp,
                  _prepare(comfy, args, "video", board, hint_override=conf["bp_first"],
                           loose_override="一采"),
                  {"ratio": args.asset_ratio, "mp": args.asset_mp,
                   "steps": args.asset_steps, "size": args.asset_size},
                  {"ratio": args.video_ratio, "mp": args.video_mp,
                   "steps": args.video_steps, "size": args.video_size})
    write_project_docs(project, board)
    save_both(args.board, project, board)

    # 合并画布：两采蓝图与参数都先备齐（两采节点建在同一张画布上）
    bp1 = _prepare(comfy, args, "video", board, hint_override=conf["bp_first"],
                   loose_override="一采")
    bp2 = _prepare(comfy, args, "video", board, hint_override=conf["bp_second"],
                   loose_override="二采")
    print(f"一采蓝图：{bp1.name}（{len(bp1.sg.get('nodes') or [])} 节点）")
    print(f"二采蓝图：{bp2.name}（{len(bp2.sg.get('nodes') or [])} 节点）")
    params1 = dict(board.get("_video_params") or {})
    params1["mp"] = float(conf["mp_first"])
    params2 = dict(board.get("_video_params") or {})
    params2["mp"] = float(conf["mp_first"])          # 与 latent 对齐的是一采分辨率
    params2["mp_second"] = float(conf["mp_second"])
    params2["steps_second"] = int(conf["steps_second"])
    params2["refine"] = float(conf["refine"])

    # 一采段
    if stage in ("auto", "first", "both"):
        segs = _stage_segments(board, args, "first", project)
        if not segs:
            print("一采：所有段都有 latent 了，跳过")
        else:
            rc = _run_stage_workflow(args, comfy, board, project, post, segs, params1,
                                     bp1, "first", bp_other=bp2, params_other=params2)
            if rc != 0 or args.dry:
                return rc

    # 二采段
    do_second = stage in ("second", "both") or (stage == "auto" and conf["auto"])
    if not do_second:
        ready = [s for s in board["segments"] if latent_ready(project, s.get("id") or "")]
        return print_second_gate(board, project, post,
                                 wf_remote(project, f"{title}_Post{post}两段式.json"),
                                 len(ready), len(board["segments"]))

    # 二采前确认一采真的在：缺了就直接说清楚，别让读取节点报「找不到文件」
    lacking = [s.get("id") or "?" for s in board["segments"]
               if not latent_ready(project, s.get("id") or "")]
    if lacking:
        raise G.ComfyError(f"这些段还没有一采 latent：{', '.join(lacking)}"
                           f" —— 先跑 `videos --board ... --stage first`")
    segs2 = _stage_segments(board, args, "second", project)
    if not segs2:
        print("二采：所有段都有成片了，跳过")
        print("== 视频完成 ==")
        print(json.dumps({"ok": True, "stage": "videos", "project": project,
                          "count": 0, "videos": []}, ensure_ascii=False, indent=1))
        return 0

    rc = _run_stage_workflow(args, comfy, board, project, post, segs2, params2,
                             bp2, "second", bp_other=bp1, params_other=params1)
    if rc != 0 or args.dry:
        return rc

    results = []
    for seg in segs2:
        sid = seg.get("id") or ""
        # 二采保存名是 <段id>_二采.mp4（一采预览是 _一采.mp4，不算成片）；
        # 也认老的 <段id>.mp4，兼容旧档。
        path = ""
        for stem in (f"{sid}_二采", sid):
            for ext in (".mp4", ".webm", ".mov"):
                p = os.path.join(project, "视频", f"{stem}{ext}")
                if os.path.isfile(p) and os.path.getsize(p) > 20000:
                    path = p
                    break
            if path:
                break
        if path:
            results.append({"segment": sid, "title": seg.get("title") or sid, "path": path,
                            "size": os.path.getsize(path)})
    summary = {"ok": len(results) == len(segs2), "stage": "videos", "project": project,
               "count": len(results), "videos": results,
               "seconds": round(time.time() - t0, 1)}
    print("== 视频完成 ==")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary["ok"] else 2


def cmd_videos(args) -> int:
    t0 = time.time()
    comfy = G.Comfy(args.addr)
    board = load_board(args.board)
    # 面板勾了「使用二采」（或命令行 --stage 点名）就走两段式，别走下面的单段式
    _stage = (getattr(args, "stage", "") or "").strip().lower()
    if _stage in ("first", "second", "both") or (
            _stage != "off" and second_conf(board)["use"]):
        G.dbg("两段式", f"走两段式：stage={_stage or 'auto'}")
        return cmd_videos_two_pass(args)
    project = project_dir(board, comfy)
    if not board.get("segments"):
        raise G.ComfyError("board.json 里没有 segments，先写视频提示词")
    missing = [s.get("id") or f"第{i + 1}段"
               for i, s in enumerate(board["segments"]) if not (s.get("prompt") or "").strip()]
    if missing:
        raise G.ComfyError(f"这些段落还没写视频提示词：{', '.join(missing)}"
                           f" —— 先把每段的 prompt 补进 board.json 再跑")
    _ensure_dirs(project, ["视频", "工作流"])
    if getattr(args, "collect", False):
        return report_collect(comfy, board, project, "videos")
    migrate_project(project)
    board = inherit_project_flags(board, project)
    # 部分号：命令行 --post > board 里写的 post > --board 文件名里的 PostN > 第 1 部分
    post = post_no(getattr(args, "post", "") or board.get("post")
                   or os.path.basename(args.board) or "") or 1
    board["post"] = post
    target_board = board_path(project, post)
    if not os.path.isfile(os.path.abspath(args.board)):
        # --board 指的老 board.json 刚被迁移搬进 剧本/ 了，别再往根目录写一份回去
        G.dbg("迁移", f"--board 已随迁移搬走，改写 {target_board}")
        args.board = target_board
    G.dbg("部分", f"Post{post} -> {os.path.relpath(target_board, project)}")
    # 见 cmd_assets：board 就是这一部分自己那份时合并 = 自己合并自己，会把段落复制一份
    same_file = os.path.abspath(args.board) == os.path.abspath(target_board)
    if not getattr(args, "fresh", False) and not same_file:
        board = merge_into_project(board, project, post)
    else:
        normalize_segment_ids(board, project, start_ep=post)

    # 用户可能在画布上自己点过运行：先把 ComfyUI output 里的片子收进 视频/，
    # 不然下面「已有视频跳过」看不到它们，会整段重跑一遍。
    if not getattr(args, "force", False):
        got = settle_from_output(comfy, board["title"], "视频",
                                 [s.get("id") for s in board["segments"]],
                                 os.path.join(project, "视频"), 20000)
        if got:
            print(f"收到 {len(got)} 段已经跑出来的视频（画布上手动跑的）：{'、'.join(got)}")

    # 分批做：已经有视频的段落不再重跑（想全部重跑加 --force，只重做几段加 --only）
    segments = list(board["segments"])
    only = {x.strip() for x in (getattr(args, "only", "") or "").split(",") if x.strip()}
    if not getattr(args, "force", False):
        done, todo = [], []
        for s in segments:
            sid = s.get("id") or ""
            hit = ""
            for ext in (".mp4", ".webm", ".mov"):
                p = os.path.join(project, "视频", f"{sid}{ext}")
                if os.path.isfile(p) and os.path.getsize(p) > 20000:
                    hit = p
                    break
            if hit and sid not in only:
                done.append(s)
            else:
                todo.append(s)
        if done:
            print(f"已有 {len(done)} 段视频，跳过：{'、'.join(s.get('id') or '?' for s in done)}"
                  f"（要重跑加 --force）")
        if not todo:
            print("== 视频完成 ==")
            print(json.dumps({"ok": True, "stage": "videos", "project": project,
                              "reused": len(done), "count": 0,
                              "videos": [{"segment": s.get("id"), "path": os.path.join(project, "视频")}
                                         for s in done]}, ensure_ascii=False, indent=1))
            return 0
        segments = todo
        print(f"本批要跑 {len(segments)} 段：{len(segments)}/{len(board['segments'])}")

    bp = _prepare(comfy, args, "video", board)
    print(f"视频蓝图：{bp.name}（{len(bp.sg.get('nodes') or [])} 节点）")
    asset_bp = _prepare(comfy, args, "asset", board)
    attach_params(board, comfy, asset_bp, bp,
                  {"ratio": args.asset_ratio, "mp": args.asset_mp,
                   "steps": args.asset_steps, "size": args.asset_size},
                  {"ratio": args.video_ratio, "mp": args.video_mp,
                   "steps": args.video_steps, "size": args.video_size})
    write_project_docs(project, board)
    save_both(args.board, project, board)
    vlang = board_lang(board).get("video", "zh")
    print(f"视频提示词语言（面板设置）：{LANG_LABEL.get(vlang, vlang)}")

    assets_by_id = {a["id"]: a for a in board["assets"]}
    image_names = {}
    missing = []
    for asset in board["assets"]:
        # 「资产图加载」节点直接读 output/<剧名>/资产图/，不再往 input 里复制一份：
        # 复制会把「文件夹里换了图」和「工作流用的图」分成两份，改完一个另一个还是旧的。
        hit = ""
        for ext in (".png", ".jpg", ".jpeg", ".webp"):
            cand = os.path.join(project, "资产图", f"{asset['name']}{ext}")
            if os.path.isfile(cand) and os.path.getsize(cand) > 1000:
                hit = cand
                break
        if not hit:
            missing.append(asset["name"])
            continue
        image_names[asset["id"]] = os.path.basename(hit)
        G.dbg("资产图", f"{asset['name']} -> {os.path.relpath(hit, project)}（节点直读，不复制）")
    if missing:
        raise G.ComfyError(f"项目文件夹里缺资产图：{missing}（先跑 assets 出图，勾了「自动生成资产」就会跑完）")

    wf_name = f"{board['title']}_Post{post}视频生成.json"
    wf_rel = wf_remote(project, wf_name)
    if args.run_only:
        text = read_workflow(comfy, project, wf_name, "视频", post)
        if text is None:
            raise G.ComfyError(f"找不到已建好的 {wf_rel}，先不带 --run-only 跑一次")
        wf = json.loads(text)
    else:
        wf = G.build_video_workflow(bp, board["title"], segments, assets_by_id,
                                    board["_video_params"], image_names, DEFAULTS["layout"])
        save_workflow_copy(comfy, wf, wf_name, project, "视频", post)
    # object_info 两条路都要（--run-only 也得拿它校验），别只在建图分支里取
    oi = comfy.object_info()
    api, node_map = G.expand_workflow(wf, return_map=True)
    G.prune_unknown_inputs(api, oi)
    errors = G.validate_api(api, oi)
    if errors:
        for e in errors[:15]:
            print(f"   ✗ {e}")
        raise G.ComfyError(f"API 图校验不过（{len(errors)} 处），不提交")

    # 画布上的全量单元（顺序 = 从上到下）。activate 要按**全量**的下标去激活，
    # 跳过已有段时不能拿「待跑子集」的下标凑（会激活错段、跑出张冠李戴的片子）。
    units_all = unit_list(wf, ("DramaSaveVideo", "SaveVideo"))
    order = [u["name"] for u in units_all]

    # 只跑 todo 里的段。--run-only 读到的是磁盘上那张**含全部段**的工作流，
    # 不过滤就会把已完成的段全部重烧一遍（2026-12-05 自检发现：跑 5 段实际跑了 8 段）。
    todo_ids = {str(s.get("id")) for s in segments}

    def _unit_sid(unit: dict) -> str:
        return (unit.get("name") or "").split(" · ")[0].strip()

    units = [u for u in units_all if _unit_sid(u) in todo_ids]
    if not units:
        raise G.ComfyError(
            f"已建好的工作流里认不出要跑的段（{', '.join(sorted(todo_ids))}）："
            f"这张工作流是旧版建的、段名对不上。去掉 --run-only 重新建一次就好，"
            f"不要按全量提交 —— 那会把已完成的段全部重跑。")
    if len(units) < len(units_all):
        print(f"只提交缺的 {len(units)} 段（工作流里共 {len(units_all)} 段，"
              f"其余已有片子不重跑）")
    save_api = {u["name"]: node_map[u["save"]] for u in units_all}
    G.dbg("校验", f"API 节点 {len(api)} 个，执行单元 {len(units_all)} 段，本次提交 "
                  + " → ".join(u["name"] for u in units))
    shown = show_on_canvas(args, wf_rel)
    focus_drama_panel(args, board["title"] or board["name"])
    if shown.get("client_id"):
        # 用画布那个前端自己的 client_id 提交：任务才会算在「当前标签」头上，
        # 不然 ComfyUI 会提示「Running... in another tab」，进度条也不在当前标签走。
        comfy.client_id = shown["client_id"]
        G.dbg("画布", f"沿用前端 client_id={comfy.client_id}")

    if args.dry:
        print(json.dumps({"ok": True, "stage": "videos", "dry": True,
                          "workflow": wf_path(project, "视频", post),
                          "api_nodes": len(api), "segments": len(segments)}, ensure_ascii=False))
        return 0

    # 自动开关没勾 → 视频工作流建完就停，等用户审片（想直接跑用 --run-only）
    if not auto_flag(board, "video") and not args.run_only:
        return print_gate(board, "videos", wf_rel, len(segments), project)

    by_seg = {}
    batch = bool(args.batch)
    if batch and len(units) < len(units_all):
        # 整批提交走的是画布上的整张工作流，会把已完成的段一起重跑 → 改装逐段
        print("（整批提交会连已完成的段一起重跑，这次改成逐段只补缺的）")
        batch = False
    if batch:
        print(f"提交视频工作流：{len(units)} 段（整批提交，按 ComfyUI 调度跑）…")
        prompt_id = submit_prompt(comfy, shown, api)
        print(f"prompt_id={prompt_id}")
        entry = comfy.wait(prompt_id, timeout=args.timeout, poll=args.poll, label="视频")
        by_seg = collect_outputs(comfy, entry)
    else:
        print(f"开始逐段生成：{len(units)} 段（从上到下），一段一段来…（最慢，耐心等）")
        entries = run_units(comfy, args, shown, units, "视频", order=order)
        by_seg = collect_outputs(comfy, entries)
    results = []
    for seg in segments:
        key = seg.get("title") or seg.get("id")
        sid = seg.get("id") or key
        # 「视频保存」节点跑完自己就把片子写在 视频/<段id>.mp4（同名覆盖），
        # 这里只确认文件确实是这一轮新写的，不用再从 history 下载搬运。
        dest = ""
        for stem in (f"{sid}_二采", sid):
            for ext in (".mp4", ".webm", ".mov"):
                cand = os.path.join(project, "视频", f"{stem}{ext}")
                if (os.path.isfile(cand) and os.path.getsize(cand) > 20000
                        and os.path.getmtime(cand) >= t0 - 5):
                    dest = cand
                    break
            if dest:
                break
        if not dest:
            # 老式 SaveVideo 建的工作流（--run-only 读到的旧档）仍按 history 下载
            item = by_seg.get(sid) or by_seg.get(key)
            if item:
                ext = os.path.splitext(item["filename"])[1] or ".mp4"
                dest = os.path.join(project, "视频", f"{sid}{ext}")
                settle_file(comfy, item, dest)
        if not dest or not os.path.isfile(dest):
            print(f"   ! {key} 没有出片")
            continue
        results.append({"segment": sid, "title": key, "path": dest,
                        "size": os.path.getsize(dest)})
        print(f"   ✓ {key} -> {dest}（{round(os.path.getsize(dest) / 1048576, 1)} MB）")

    summary = {"ok": len(results) == len(segments), "stage": "videos",
               "project": project, "count": len(results), "videos": results,
               "seconds": round(time.time() - t0, 1)}
    print("== 视频完成 ==")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if summary["ok"] else 2


def cmd_expand(args) -> int:
    comfy = G.Comfy(args.addr)
    with open(args.infile, "r", encoding="utf-8") as fh:
        wf = json.load(fh)
    oi = comfy.object_info()
    api = G.expand_workflow(wf)
    G.prune_unknown_inputs(api, oi)
    errors = G.validate_api(api, oi)
    print(f"API 节点：{len(api)}；错误：{len(errors)}")
    for e in errors[:20]:
        print(f"  ✗ {e}")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(api, fh, ensure_ascii=False, indent=1)
        print(f"已写出 {args.out}")
    return 0 if not errors else 1


def cmd_page(args) -> int:
    """技能一开跑就调：把 ComfyUI 页面摆到用户眼前（不载入任何工作流）。

    用户 2026-12-04 要求：技能开始运行时就把 ComfyUI 页面打开，后面资产工作流、
    视频工作流都在这同一个窗口里长出来，跑完留在画布上给他看。
    """
    comfy = G.Comfy(args.addr)
    comfy.ping()
    import show_canvas
    info = show_canvas.ensure_page(args.addr)
    print(f"ComfyUI 页面已就绪（{info['how']}）：{args.addr}")
    print(json.dumps(info, ensure_ascii=False))
    return 0


def cmd_show(args) -> int:
    """把 ComfyUI workflows 目录里的某份工作流直接铺到画布上。"""
    comfy = G.Comfy(args.addr)
    comfy.ping()
    info = show_on_canvas(args, args.file)
    if not info:
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=1))
    return 0


def cmd_wfmove(args) -> int:
    """把 workflows 根目录上散着的老工作流收进 `workflows/sun/<剧名>/`。

    认的规则：文件名 `<剧名>_...生成.json`，且 output 下真有这个剧名文件夹 ——
    只搬技能自己建的，不碰用户手存的工作流（qwen2.5 / Qwen-Image 那些）。
    """
    comfy = G.Comfy(args.addr)
    root = os.environ.get("DRAMA3_ROOT")
    if not root:
        try:
            cr = comfy.comfy_root()
        except Exception:  # noqa: BLE001
            cr = None
        root = os.path.join(cr, "output") if cr else ""
    try:
        cr = comfy.comfy_root()
    except Exception:  # noqa: BLE001
        cr = ""
    if not cr:
        cr = os.path.dirname(root)          # root 是 <ComfyUI>/output，往上一层就是 ComfyUI
    wf_dir = os.path.join(cr, "user", "default", "workflows")
    if not os.path.isdir(wf_dir):
        print(f"✗ 找不到 ComfyUI 工作流目录：{wf_dir}")
        return 1
    projects = set()
    if os.path.isdir(root):
        projects = {d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d))}

    moved, skipped = 0, []
    for fn in sorted(os.listdir(wf_dir)):
        if not fn.lower().endswith(".json"):
            continue
        stem = fn[:-5]
        hit = ""
        for name in projects:
            if stem.startswith(name + "_"):
                hit = name
                break
        if not hit:
            skipped.append(fn)
            continue
        src = os.path.join(wf_dir, fn)
        dst_dir = os.path.join(wf_dir, WF_SUBDIR, hit)
        dst = os.path.join(dst_dir, fn)
        if os.path.exists(dst):
            print(f"跳过（目标已存在）：{WF_SUBDIR}/{hit}/{fn}")
            continue
        if args.dry:
            print(f"（dry）{fn}  ->  {WF_SUBDIR}/{hit}/{fn}")
            moved += 1
            continue
        os.makedirs(dst_dir, exist_ok=True)
        try:
            os.replace(src, dst)
        except OSError as err:  # noqa: BLE001
            print(f"✗ 搬不动 {fn}：{err}")
            continue
        print(f"{fn}  ->  {WF_SUBDIR}/{hit}/{fn}")
        moved += 1
    print(f"== 共处理 {moved} 个；根目录剩下 {len(skipped)} 个（不是技能建的，没动）==")
    return 0


def cmd_migrate(args) -> int:
    """把老布局项目（根下 board.json / 剧本.txt / 提示词.txt）整理成 Post 结构。"""
    comfy = G.Comfy(args.addr)
    root = os.environ.get("DRAMA3_ROOT")
    if not root:
        cr = comfy.comfy_root()
        root = os.path.join(cr, "output") if cr else os.path.join(os.getcwd(), "output")

    targets = []
    if args.all:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        targets = [os.path.join(root, n) for n in names
                   if os.path.isdir(os.path.join(root, n))]
    else:
        t = args.project
        if not os.path.isdir(t):
            t = os.path.join(root, args.project)
        targets = [t]

    hit = 0
    for t in targets:
        if not os.path.isdir(t):
            print(f"跳过：{t}（目录不在）")
            continue
        if migrate_project(t):
            hit += 1
        else:
            G.dbg("迁移", f"{os.path.basename(t)} 已经是新结构")
    print(f"整理完成：{hit} 个项目搬成了 Post 结构（每个项目里留了 _旧布局备份_* 目录）")
    return 0


# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="drama_v3", description="AutoDrama V3")
    parser.add_argument("--addr", default="http://127.0.0.1:8188")
    parser.add_argument("--debug", action="store_true", help="打印每一步的调试信息")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_probe = sub.add_parser("probe", help="探活 + 报蓝图")
    p_probe.set_defaults(func=cmd_probe)

    p_bp = sub.add_parser("blueprints", help="列蓝图 / 装自带蓝图")
    p_bp.add_argument("--install", action="store_true")
    p_bp.set_defaults(func=cmd_blueprints)

    for name, func in (("assets", cmd_assets), ("videos", cmd_videos)):
        p = sub.add_parser(name)
        p.add_argument("--board", required=True)
        p.add_argument("--dry", action="store_true", help="只建图校验，不提交运行")
        p.add_argument("--collect", action="store_true",
                       help="只收成品：把用户在画布上自己点运行跑出来的图/片收进项目目录，不建图不提交")
        p.add_argument("--no-show", action="store_true", help="不自动把工作流铺到 ComfyUI 画布上")
        p.add_argument("--run-only", action="store_true", help="用已建好的工作流直接跑")
        p.add_argument("--batch", action="store_true",
                       help="整批一次提交（快，但各单元完成顺序由 ComfyUI 调度；默认逐张/逐段按顺序跑）")
        p.add_argument("--force", action="store_true",
                       help="已有资产图 / 视频也重跑（默认跳过已生成的，只补缺的）")
        p.add_argument("--only", default="",
                       help="只重跑这几个（逗号分隔：资产名 / 段落 id），其余已有的一律跳过")
        p.add_argument("--fresh", action="store_true",
                       help="不合并项目里的旧 board，当全新一部剧重做（默认按剧名自动合并续做）")
        p.add_argument("--post", default="",
                       help="第几部分：1=Post1、2=Post2…（默认从 board 的 post 字段或 --board 文件名里的 PostN 推）")
        p.add_argument("--timeout", type=int, default=DEFAULTS["run"]["assetTimeoutSec" if name == "assets"
                                                                    else "videoTimeoutSec"])
        p.add_argument("--poll", type=float, default=float(DEFAULTS["run"]["pollSec"]))
        p.add_argument("--asset-blueprint")
        p.add_argument("--video-blueprint")
        p.add_argument("--auto-install", action="store_true", default=True)
        p.add_argument("--skip-video-bp", action="store_true")
        p.add_argument("--asset-ratio")
        p.add_argument("--asset-mp", type=float)
        p.add_argument("--asset-steps", type=int)
        p.add_argument("--asset-size")
        p.add_argument("--video-ratio")
        p.add_argument("--video-mp", type=float)
        p.add_argument("--video-steps", type=int)
        p.add_argument("--video-size")
        if name == "videos":
            p.add_argument("--stage", default="",
                           choices=["", "auto", "first", "second", "both", "off"],
                           help="两段式阶段：auto=按面板设置 / first=只跑一采存 latent / "
                                "second=只跑二采出片 / both=一采完直接二采 / off=强制单段式")
        p.set_defaults(func=func)

    p_mig = sub.add_parser("migrate", help="老项目整理成 Post1/Post2 结构（带备份）")
    p_mig.add_argument("--project", default="", help="项目目录或剧名")
    p_mig.add_argument("--all", action="store_true", help="整理 output 下所有项目")
    p_mig.set_defaults(func=cmd_migrate)

    p_wfm = sub.add_parser("wfmove", help="把 workflows 根目录上技能建的老工作流收进 sun/<剧名>/")
    p_wfm.add_argument("--dry", action="store_true", help="只打印，不真搬")
    p_wfm.set_defaults(func=cmd_wfmove)

    p_exp = sub.add_parser("expand", help="画布工作流转 API 图")
    p_exp.add_argument("--in", dest="infile", required=True)
    p_exp.add_argument("--out")
    p_exp.set_defaults(func=cmd_expand)

    p_page = sub.add_parser("page", help="把 ComfyUI 页面开出来（技能一开跑就调，不载工作流）")
    p_page.set_defaults(func=cmd_page)

    p_show = sub.add_parser("show", help="把已建好的工作流铺到 ComfyUI 画布上显示")
    p_show.add_argument("--file", required=True,
                        help="workflows 目录下的相对路径，可带子目录（如 sun/剧名/xxx.json）")
    p_show.add_argument("--title", help="画布上标签显示的名字，默认取文件名")
    p_show.set_defaults(func=cmd_show)

    args = parser.parse_args(argv)
    if args.debug:
        G.DEBUG = True
        os.environ["DRAMA_V3_DEBUG"] = "1"   # show_canvas 的调试行也一起打开
    try:
        return args.func(args)
    except G.ComfyError as err:
        print(f"✗ {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
