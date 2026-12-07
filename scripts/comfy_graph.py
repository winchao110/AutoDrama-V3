# -*- coding: utf-8 -*-
"""AutoDrama V3 · ComfyUI 图工具（只依赖 Python 标准库）

职责：
  1) ComfyUI HTTP 客户端（探活 / object_info / userdata / 上传 / 队列 / 历史 / 下载）
  2) 自定义蓝图（子工作流）发现、默认参数读取、首次安装
  3) 用蓝图拼一张可运行的画布工作流（UI JSON）
  4) 把带子图实例的 UI 工作流展开成 ComfyUI 能执行的 API prompt
  5) 静态校验 API prompt（对着 object_info 查节点、必填项、连线类型）

调试：环境变量 DRAMA_V3_DEBUG=1 打开，每步输出编号信息。
"""

from __future__ import annotations

import copy
import json
import mimetypes
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

DEBUG = os.environ.get("DRAMA_V3_DEBUG", "") == "1"

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLUEPRINT_DIR = os.path.join(SKILL_DIR, "assets", "blueprints")
DEFAULTS_PATH = os.path.join(SKILL_DIR, "assets", "defaults.json")

UI_ONLY_TYPES = {"MarkdownNote", "Note"}
PASSTHROUGH_TYPES = {"Reroute"}
LINK_TYPES_ONLY = {"IMAGE", "MASK", "LATENT", "MODEL", "CLIP", "VAE", "CONDITIONING",
                   "VIDEO", "AUDIO", "CONTROL_NET", "STYLE_MODEL", "CLIP_VISION", "SIGMAS"}


def dbg(step: str, msg) -> None:
    if DEBUG:
        print(f"[{step}] {msg}", flush=True)


def say(msg) -> None:
    print(msg, flush=True)


class ComfyError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# 1. HTTP 客户端
# --------------------------------------------------------------------------- #
class Comfy:
    def __init__(self, addr: str = "http://127.0.0.1:8188"):
        self.addr = addr.rstrip("/")
        self.client_id = str(uuid.uuid4())
        self._oi = None

    # -- 基础请求 ---------------------------------------------------------- #
    def _req(self, path, data=None, method=None, timeout=30, raw=False, headers=None):
        url = self.addr + path
        req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", "replace")[:1200]
            raise ComfyError(f"{method or 'GET'} {path} -> HTTP {err.code}: {detail}")
        except urllib.error.URLError as err:
            raise ComfyError(
                f"连不上 ComfyUI（{self.addr}）—— ComfyUI 好像没在运行。\n"
                f"   请先启动 ComfyUI，等 8188 端口起来（浏览器能打开 {self.addr}）后再跑本技能。\n"
                f"   原始错误：{err.reason}")
        if raw:
            return body
        if not body:
            return None
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body.decode("utf-8", "replace")

    def _post_json(self, path, obj, timeout=60):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return self._req(path, data=body, method="POST", timeout=timeout,
                         headers={"Content-Type": "application/json"})

    def _post_multipart(self, path, fields, files, timeout=120):
        boundary = "----DramaV3" + uuid.uuid4().hex
        chunks = []
        for key, value in fields.items():
            chunks.append(f"--{boundary}\r\n".encode())
            chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode())
            chunks.append(f"{value}\r\n".encode())
        for key, (filename, content, ctype) in files.items():
            chunks.append(f"--{boundary}\r\n".encode())
            chunks.append(
                f'Content-Disposition: form-data; name="{key}"; filename="{filename}"\r\n'.encode("utf-8")
            )
            chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode())
            chunks.append(content + b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        body = b"".join(chunks)
        return self._req(path, data=body, method="POST", timeout=timeout,
                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})

    # -- 环境 -------------------------------------------------------------- #
    def ping(self) -> dict:
        return self._req("/system_stats", timeout=8)

    def object_info(self, refresh=False) -> dict:
        if self._oi is None or refresh:
            self._oi = self._req("/object_info", timeout=60)
        return self._oi

    def ratios(self) -> list:
        try:
            spec = self.object_info()["ResolutionSelector"]["input"]["required"]["aspect_ratio"]
            return list(spec[1].get("options") or [])
        except Exception:
            return []

    def comfy_root(self):
        try:
            argv = self.ping().get("system", {}).get("argv") or []
        except Exception:
            return None
        if not argv:
            return None
        root = os.path.dirname(os.path.abspath(argv[0]))
        return root if os.path.isdir(root) else None

    # -- userdata ---------------------------------------------------------- #
    def list_userdata(self, dir_name: str) -> list:
        data = self._req(f"/userdata?dir={urllib.parse.quote(dir_name)}", timeout=15)
        return data or []

    @staticmethod
    def _ud_path(dir_name: str, filename: str) -> str:
        """userdata 的 {file} 必须带上子目录一起编码成一段：workflows%2F剧名.json。

        注意：`?dir=xxx` 这个查询参数服务端**根本不看**（get_user_data_path 只取 path 里的 file），
        只靠 query 写，文件会掉到 user 根目录，工作流列表里永远看不到。
        """
        joined = f"{dir_name}/{filename}" if dir_name else filename
        return urllib.parse.quote(joined, safe="")

    def read_userdata(self, dir_name: str, filename: str):
        """读 userdata 文件文本，读不到返回 None（调用方可以走磁盘兜底）。"""
        path = f"/userdata/{self._ud_path(dir_name, filename)}"
        try:
            data = self._req(path, timeout=30, raw=True)
            return data.decode("utf-8")
        except ComfyError:
            return None

    def write_userdata(self, dir_name: str, filename: str, text: str, overwrite=True) -> str:
        path = (f"/userdata/{self._ud_path(dir_name, filename)}"
                f"?overwrite={'true' if overwrite else 'false'}")
        res = self._req(path, data=text.encode("utf-8"), method="POST", timeout=90,
                        headers={"Content-Type": "application/json"})
        return res if isinstance(res, str) else str(res)

    def delete_userdata(self, dir_name: str, filename: str) -> None:
        self._req(f"/userdata/{self._ud_path(dir_name, filename)}", method="DELETE", timeout=20)

    # -- 资源 -------------------------------------------------------------- #
    def upload_image(self, path: str, subfolder: str = "") -> str:
        name = os.path.basename(path)
        ctype = mimetypes.guess_type(name)[0] or "image/png"
        with open(path, "rb") as fh:
            content = fh.read()
        res = self._post_multipart("/upload/image",
                                   {"subfolder": subfolder or "", "overwrite": "true", "type": "input"},
                                   {"image": (name, content, ctype)})
        if isinstance(res, dict) and res.get("name"):
            sub = res.get("subfolder") or ""
            return f"{sub}/{res['name']}" if sub else res["name"]
        raise ComfyError(f"上传参考图失败：{path} -> {res}")

    # -- 队列 -------------------------------------------------------------- #
    def queue_prompt(self, api_graph: dict) -> str:
        res = self._post_json("/prompt", {"prompt": api_graph, "client_id": self.client_id}, timeout=120)
        if not isinstance(res, dict) or not res.get("prompt_id"):
            raise ComfyError(f"提交失败：{res}")
        if res.get("node_errors"):
            raise ComfyError("提交被拒（节点错误）：" + json.dumps(res["node_errors"], ensure_ascii=False)[:1500])
        return res["prompt_id"]

    def history(self, prompt_id: str):
        data = self._req(f"/history/{prompt_id}", timeout=30)
        return (data or {}).get(prompt_id)

    def queue_state(self) -> dict:
        return self._req("/queue", timeout=20) or {}

    def cancel(self, prompt_id: str) -> None:
        try:
            self._post_json("/queue", {"delete": [prompt_id]}, timeout=20)
        except ComfyError:
            pass

    def view_bytes(self, filename: str, subfolder: str = "", type_: str = "output") -> bytes:
        query = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder, "type": type_})
        return self._req(f"/view?{query}", timeout=180, raw=True)

    def wait(self, prompt_id: str, timeout: int = 3600, poll: float = 3.0, label: str = "") -> dict:
        t0 = time.time()
        last_note = 0.0
        while True:
            entry = self.history(prompt_id)
            if entry:
                status = (entry.get("status") or {}).get("status_str")
                if status and status != "success":
                    msgs = (entry.get("status") or {}).get("messages") or []
                    raise ComfyError(f"{label} 执行失败：{json.dumps(msgs, ensure_ascii=False)[:1200]}")
                return entry
            state = self.queue_state()
            running = [x[1] for x in state.get("queue_running") or []]
            pending = [x[1] for x in state.get("queue_pending") or []]
            if prompt_id not in running and prompt_id not in pending:
                # 可能刚好落盘，再查一次
                entry = self.history(prompt_id)
                if entry:
                    continue
                raise ComfyError(f"{label} 任务从队列消失且没有历史（可能被中断）")
            now = time.time()
            if now - last_note >= 20:
                last_note = now
                order = "执行中" if prompt_id in running else f"排队第 {pending.index(prompt_id) + 1} 位"
                say(f"    … {label} {order}，已等 {int(now - t0)}s")
            if now - t0 > timeout:
                raise ComfyError(f"{label} 超时（{timeout}s），prompt_id={prompt_id}")
            time.sleep(poll)

    def outputs_of(self, entry: dict) -> dict:
        return entry.get("outputs") or {}


# --------------------------------------------------------------------------- #
# 2. 蓝图（子工作流）
# --------------------------------------------------------------------------- #
class Blueprint:
    """一份自定义蓝图 = 一个子图实例 + 它的定义。"""

    def __init__(self, name: str, data: dict, source: str):
        self.name = name
        self.data = data
        self.source = source

    @property
    def proto(self) -> dict:
        return self.data

    @property
    def sg(self) -> dict:
        sgs = (self.data.get("definitions") or {}).get("subgraphs") or []
        if not sgs:
            raise ComfyError(f"蓝图 {self.name} 里没有子图定义")
        return sgs[0]

    @property
    def instance(self) -> dict:
        nodes = self.data.get("nodes") or []
        if not nodes:
            raise ComfyError(f"蓝图 {self.name} 里没有实例节点")
        for node in nodes:
            if node.get("type") == self.sg.get("id"):
                return node
        return nodes[0]

    @property
    def defaults(self) -> dict:
        """蓝图里写死的参数值（跟着蓝图走的就是这份）。"""
        node = self.instance
        named = node.get("widgets_values_named")
        if named:
            return dict(named)
        names = [i["widget"]["name"] for i in node.get("inputs", []) if i.get("widget")]
        return dict(zip(names, node.get("widgets_values") or []))

    @property
    def input_names(self) -> dict:
        """规范参数名 -> 蓝图里的真实输入名。"""
        out = {"prompt": None, "ratio": None, "mp": None, "steps": None,
               "duration": None, "hd": None, "refs": [],
               # 两段式（一采 / 二采）用的额外口
               "latent_save": None, "latent_load": None,
               "target_mp": None, "refine_steps": None}
        for item in self.sg.get("inputs") or []:
            name = item.get("name") or ""
            low = name.lower()
            label = item.get("label") or ""
            typ = item.get("type")
            if typ == "IMAGE" and low.startswith("ref_images"):
                out["refs"].append(name)
            elif typ == "STRING":
                # 提示词优先按名字 / 标签认，别让 filename_prefix、load_path 抢走
                if low == "prompt" or "提示词" in label:
                    if out["prompt"] is None:
                        out["prompt"] = name
                elif "load" in low or "read" in low or "读取" in label:
                    out["latent_load"] = name
                elif ("save" in low or "filename" in low or "prefix" in low
                      or "latent" in low or "保存" in label):
                    out["latent_save"] = name
                elif out["prompt"] is None:
                    out["prompt"] = name          # 老蓝图只有一个 STRING，那就是提示词
            elif typ == "COMBO" and out["ratio"] is None:
                out["ratio"] = name
            elif typ == "FLOAT":
                if "target" in low or "second" in low or "二采" in label:
                    out["target_mp"] = name
                elif "mega" in low or low.endswith("_mp") or "分辨率" in label:
                    if out["mp"] is None:
                        out["mp"] = name
                elif out["duration"] is None:
                    out["duration"] = name
            elif typ == "INT":
                if "refine" in low or "修复" in label or "高清" in label:
                    out["refine_steps"] = name
                elif out["steps"] is None:
                    out["steps"] = name
            elif typ == "BOOLEAN" and out["hd"] is None:
                out["hd"] = name
        return out

    def describe(self) -> dict:
        names = self.input_names
        d = self.defaults
        return {
            "name": self.name,
            "source": self.source,
            "subgraph_id": self.sg.get("id"),
            "nodes": len(self.sg.get("nodes") or []),
            "inputs": [f"{i.get('name')}:{i.get('type')}" for i in self.sg.get("inputs") or []],
            "prompt_input": names["prompt"],
            "ratio": d.get(names["ratio"]) if names["ratio"] else None,
            "megapixels": d.get(names["mp"]) if names["mp"] else None,
            "steps": d.get(names["steps"]) if names["steps"] else None,
        }


def _subgraph_dirs(comfy: Comfy) -> list:
    root = comfy.comfy_root()
    if not root:
        return []
    found = []
    user_root = os.path.join(root, "user")
    if os.path.isdir(user_root):
        for child in os.listdir(user_root):
            cand = os.path.join(user_root, child, "subgraphs")
            if os.path.isdir(cand):
                found.append(cand)
    return found


def discover_blueprints(comfy: Comfy) -> list:
    """列出 ComfyUI 里的自定义蓝图。中文名走磁盘兜底（ComfyUI 的 userdata 读接口对中文名会 404）。"""
    names = []
    try:
        names = comfy.list_userdata("subgraphs")
    except ComfyError as err:
        dbg("蓝图1", f"userdata 列表失败：{err}")
    dbg("蓝图1", f"接口列出蓝图 {len(names)} 个：{names}")

    disk_dirs = _subgraph_dirs(comfy)
    dbg("蓝图2", f"磁盘蓝图目录：{disk_dirs}")

    files = {}
    for name in names:
        files[name] = os.path.join(disk_dirs[0], name) if disk_dirs else None
    if not names:
        for d in disk_dirs:
            for fn in os.listdir(d):
                if fn.lower().endswith(".json"):
                    files[fn] = os.path.join(d, fn)
    dbg("蓝图2", f"待读蓝图 {list(files)}")

    out = []
    for filename, disk_path in files.items():
        text = comfy.read_userdata("subgraphs", filename)
        source = "http"
        if text is None and disk_path and os.path.isfile(disk_path):
            with open(disk_path, "r", encoding="utf-8") as fh:
                text = fh.read()
            source = "disk"
        if text is None:
            dbg("蓝图3", f"跳过 {filename}：接口与磁盘都读不到")
            continue
        try:
            data = json.loads(text)
            bp = Blueprint(os.path.splitext(filename)[0], data, source)
            bp.sg  # noqa: B018 触发一次结构校验
            out.append(bp)
        except Exception as err:
            dbg("蓝图3", f"跳过 {filename}：{err}")
    dbg("蓝图4", f"可用蓝图 {[(b.name, b.source) for b in out]}")
    return out


def pick_blueprint(blueprints: list, keyword: str, name_hint: str = None) -> Blueprint:
    """按面板/命令行给的名字选蓝图；名字对不上先宽容匹配，实在没有才报错。

    面板里手抄蓝图名容易差一点（多个「生」字、带 .json、多空格），所以三级匹配：
    完全一致 → 忽略空格/大小写后一致 → 一方包含另一方。
    """
    if name_hint:
        hint = str(name_hint).strip()
        if hint.lower().endswith(".json"):
            hint = hint[:-5].strip()
        if hint:
            for bp in blueprints:
                if bp.name == hint:
                    return bp
            norm = lambda s: "".join(str(s).split()).lower()  # noqa: E731
            for bp in blueprints:
                if norm(bp.name) == norm(hint):
                    say(f"   · 蓝图名按面板设置「{hint}」用了 {bp.name}")
                    return bp
            for bp in blueprints:
                if norm(hint) in norm(bp.name) or norm(bp.name) in norm(hint):
                    say(f"   · 面板写的「{hint}」不完全对，用最接近的 {bp.name}"
                        f"（现有：{[b.name for b in blueprints]}）")
                    return bp
            # 手抄名字常差一两个字（比如「参考视频默认」漏了「生」），按相似度兜一下：
            # 只有明显像（≥0.55）才认，免得把 A 剧本的图建到 B 蓝图上去
            import difflib
            scored = sorted(((difflib.SequenceMatcher(None, norm(hint), norm(b.name)).ratio(), b)
                             for b in blueprints), key=lambda x: -x[0])
            if scored and scored[0][0] >= 0.55:
                best = scored[0][1]
                say(f"   · 面板写的「{hint}」没有同名蓝图，按相似度用 {best.name}"
                    f"（现有：{[b.name for b in blueprints]}）")
                return best
            raise ComfyError(f"没有名为 {hint} 的蓝图，现有：{[b.name for b in blueprints]}")
    hits = [b for b in blueprints if keyword in b.name]
    if not hits:
        raise ComfyError(f"没找到名字带「{keyword}」的蓝图，现有：{[b.name for b in blueprints]}")
    if len(hits) > 1:
        hits.sort(key=lambda b: (0 if "默认" in b.name else 1, len(b.name)))
        say(f"   ⚠ 名字带「{keyword}」的蓝图有 {len(hits)} 个：{[b.name for b in hits]}；"
            f"本次用 {hits[0].name}（要换用 --*-blueprint 指定）")
    return hits[0]


def list_blueprint_files() -> list:
    """技能自带蓝图文件名（按名字排）。"""
    if not os.path.isdir(BLUEPRINT_DIR):
        return []
    return sorted(f for f in os.listdir(BLUEPRINT_DIR) if f.lower().endswith(".json"))


def install_blueprints(comfy: Comfy, only_missing=True) -> list:
    """技能自带 3 份蓝图，用户第一次用（ComfyUI 里一个自定义蓝图都没有）时装上去。"""
    existing = set()
    try:
        existing = set(comfy.list_userdata("subgraphs"))
    except ComfyError:
        pass
    installed = []
    for fn in sorted(os.listdir(BLUEPRINT_DIR)):
        if not fn.lower().endswith(".json"):
            continue
        if only_missing and fn in existing:
            dbg("装蓝图", f"{fn} 已存在，跳过")
            continue
        with open(os.path.join(BLUEPRINT_DIR, fn), "r", encoding="utf-8") as fh:
            text = fh.read()
        comfy.write_userdata("subgraphs", fn, text, overwrite=True)
        installed.append(fn)
        dbg("装蓝图", f"已写入 subgraphs/{fn}")
    return installed


# --------------------------------------------------------------------------- #
# 3. 画布工作流构建
# --------------------------------------------------------------------------- #
def load_defaults() -> dict:
    with open(DEFAULTS_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _normalize_positions(sg: dict) -> None:
    """把子图内部节点平移到左上角，用户双击进去看到的是整齐一块。"""
    nodes = sg.get("nodes") or []
    if not nodes:
        return
    xs = [n.get("pos", [0, 0])[0] for n in nodes]
    ys = [n.get("pos", [0, 0])[1] for n in nodes]
    dx, dy = 60 - min(xs), 60 - min(ys)
    if abs(dx) < 1 and abs(dy) < 1:
        return
    for n in nodes:
        pos = n.get("pos") or [0, 0]
        n["pos"] = [pos[0] + dx, pos[1] + dy]
    for g in sg.get("groups") or []:
        b = g.get("bounding")
        if b and len(b) == 4:
            g["bounding"] = [b[0] + dx, b[1] + dy, b[2], b[3]]


class CanvasBuilder:
    def __init__(self, title: str):
        self.title = title
        self.nodes = []
        self.links = []
        self.groups = []
        self.subgraphs = []
        self._nid = 0
        self._lid = 0

    def nid(self) -> int:
        self._nid += 1
        return self._nid

    def lid(self) -> int:
        self._lid += 1
        return self._lid

    def add_group(self, title: str, bounding, color="#3f789e") -> None:
        self.groups.append({
            "id": len(self.groups) + 1,
            "title": title,
            "bounding": [round(v, 1) for v in bounding],
            "color": color,
            "flags": {},
        })

    def add_instance(self, bp: Blueprint, values: dict, pos, size):
        sg = bp.sg
        inst = copy.deepcopy(bp.instance)
        new_uuid = str(uuid.uuid4())
        inst["id"] = self.nid()
        inst["type"] = new_uuid
        inst["pos"] = [round(pos[0], 1), round(pos[1], 1)]
        inst["size"] = list(size)
        inst["order"] = len(self.nodes)
        inst["mode"] = 0
        named = dict(bp.defaults)
        for key, val in values.items():
            if key in named:
                named[key] = val
        inst["widgets_values_named"] = named
        inst["widgets_values"] = list(named.values())
        for slot in inst.get("inputs") or []:
            slot["link"] = None
        props = dict(inst.get("properties") or {})
        props.pop("previewExposures", None)
        inst["properties"] = props
        for out in inst.get("outputs") or []:
            out["links"] = []

        sg_copy = copy.deepcopy(sg)
        sg_copy["id"] = new_uuid
        _normalize_positions(sg_copy)
        self.subgraphs.append(sg_copy)
        self.nodes.append(inst)
        dbg("建图", f"实例节点 id={inst['id']} 蓝图={bp.name} 新子图 id={new_uuid}")
        return inst

    def link(self, origin: int, origin_slot: int, target: int, target_slot: int, type_: str) -> int:
        lid = self.lid()
        self.links.append([lid, origin, origin_slot, target, target_slot, type_])
        return lid

    def workflow(self) -> dict:
        ds_x = min([n["pos"][0] for n in self.nodes], default=0)
        ds_y = min([n["pos"][1] for n in self.nodes], default=0)
        return {
            "id": str(uuid.uuid4()),
            "revision": 0,
            "last_node_id": self._nid,
            "last_link_id": self._lid,
            "nodes": self.nodes,
            "links": self.links,
            "groups": self.groups,
            "definitions": {"subgraphs": self.subgraphs},
            "config": {},
            "extra": {"ds": {"scale": 0.55, "offset": [80 - ds_x, 80 - ds_y]}},
            "version": 0.4,
        }


def _values_for_asset(bp: Blueprint, prompt: str, params: dict) -> dict:
    names = bp.input_names
    if not names["prompt"]:
        raise ComfyError(f"蓝图 {bp.name} 没有文本输入，无法写入提示词")
    values = {names["prompt"]: prompt}
    if names["ratio"]:
        values[names["ratio"]] = params["ratio"]
    if names["mp"]:
        values[names["mp"]] = float(params["mp"])
    if names["steps"]:
        values[names["steps"]] = int(params["steps"])
    return values


def _values_for_video(bp: Blueprint, prompt: str, seg: dict, params: dict,
                      latent_rel: str = None, stage: str = None) -> dict:
    names = bp.input_names
    if not names["prompt"]:
        raise ComfyError(f"蓝图 {bp.name} 没有文本输入，无法写入视频提示词")
    values = {names["prompt"]: prompt}
    if names["ratio"]:
        values[names["ratio"]] = params["ratio"]
    if names["mp"]:
        values[names["mp"]] = float(params["mp"])
    if names["steps"]:
        values[names["steps"]] = int(params["steps"])
    if names["duration"]:
        # 每段自己的秒数优先；实传就是原时长，取整（用户 2026-12-02 明确：不要再 ×5/6）
        sec = seg.get("duration") or seg.get("sec") or params.get("sec") or 7
        values[names["duration"]] = int(round(float(sec)))
    if names["hd"] is not None and params.get("hd") is not None:
        values[names["hd"]] = bool(params["hd"])

    # 两段式：一采写 save_path，二采写 load_path，两边**填同一串**才接得上
    if latent_rel:
        if stage == "second" and names["latent_load"]:
            values[names["latent_load"]] = latent_rel
        elif names["latent_save"]:
            values[names["latent_save"]] = latent_rel
    if stage == "second":
        if names["target_mp"]:
            values[names["target_mp"]] = float(params.get("mp_second") or 0.8)
        if names["refine_steps"]:
            values[names["refine_steps"]] = int(params.get("steps_second") or 2)
        # 精修强度没走 input_names（名字对不上），按蓝图里有没有这个默认键直接填
        if "refine_strength" in bp.defaults:
            strength = params.get("refine")
            values["refine_strength"] = float(0.3 if strength is None else strength)
    return values


KIND_ORDER = ["character", "scene", "prop"]
KIND_LABEL = {"character": "人物", "scene": "场景", "prop": "道具"}
KIND_COLOR = {"character": "#4f8a5b", "scene": "#8a6f4f", "prop": "#4f6f8a"}


def _bucket_by_kind(assets: list, kind_order) -> list:
    """按 kind 分桶，保持 board 里的原顺序；未知 kind 追加在最后。"""
    buckets = {}
    for asset in assets:
        buckets.setdefault(asset.get("kind") or "prop", []).append(asset)
    order = [k for k in kind_order if buckets.get(k)]
    order += [k for k in buckets if k not in order]
    return [(k, buckets[k]) for k in order]


def build_asset_workflow(bp: Blueprint, title: str, assets: list, params: dict, layout: dict) -> dict:
    """一列一种资产：人物一列、场景一列、道具一列，列内按 board 顺序从上往下排。"""
    builder = CanvasBuilder(title)
    cw = float(layout.get("assetCellWidth") or 1120)      # 列宽（含列内左右留白）
    ch = float(layout.get("assetCellHeight") or 560)      # 行高
    gap = float(layout.get("assetColumnGap") or 120)      # 列间距
    head = float(layout.get("assetColumnHead") or 140)    # 列标题区高度
    kind_order = layout.get("kindOrder") or KIND_ORDER
    labels = dict(KIND_LABEL)
    labels.update(layout.get("kindLabels") or {})

    cols = _bucket_by_kind(assets, kind_order)
    dbg("建图", "资产分列：" + "；".join(f"{labels.get(k, k)}={len(v)}" for k, v in cols))

    # 1) 只算列位，不画分组框。视频工作流早先按用户要求删了分组框（跟着画布重绘、
    #    节点一多就卡）；资产这边也一起去掉 —— 一个资产两个框，20 个资产就是 30 个框。
    plans = []
    for ci, (kind, items) in enumerate(cols):
        col_x = ci * (cw + gap)
        plans.append((col_x, kind, items))

    # 2) 逐列逐行摆节点
    for col_x, kind, items in plans:
        for ri, asset in enumerate(items):
            x, y = col_x, head + ri * ch
            values = _values_for_asset(bp, asset["prompt"], params)
            inst = builder.add_instance(bp, values, (x, y), (470, 340))

            save_id = builder.nid()
            # 直接落到 <剧名>/资产图/ 子目录：项目目录只有固定那几项，根目录不许散落 _00001_ 文件
            prefix = f"{title}/资产图/{asset['name']}"
            lid = builder.link(inst["id"], 0, save_id, 0, "IMAGE")
            inst["outputs"][0]["links"] = [lid]
            builder.nodes.append({
                "id": save_id,
                "type": "SaveImage",
                "pos": [round(x + 540, 1), round(y + 6, 1)],
                "size": [400, 340],
                "flags": {},
                "order": len(builder.nodes),
                "mode": 0,
                "inputs": [{"name": "images", "type": "IMAGE", "link": lid}],
                "outputs": [{"name": "images", "type": "IMAGE", "links": []}],
                "title": asset["name"],
                "properties": {"cnr_id": "comfy-core", "ver": "0.47.0", "Node name for S&R": "SaveImage"},
                "widgets_values": [prefix],
                "widgets_values_named": {"filename_prefix": prefix},
            })
    dbg("建图", f"资产画布完成：{len(assets)} 个资产 / {len(cols)} 列，"
               f"{len(builder.nodes)} 个节点（无分组框）")
    return builder.workflow()


# --------------------------------------------------------------------------- #
# 参考图池：资产图统一装进「多图载入」节点（用户 2026-12-06 指定，替掉一资产一节点）
# --------------------------------------------------------------------------- #
POOL_PER_NODE = 9          # 「多图载入」节点固定 9 个 IMAGE 输出（image1..image9）


def _asset_image_rel(title: str, asset: dict, image_names: dict) -> str:
    """资产图在多图载入节点里写的路径：`<剧名>/资产图/<文件名>`（相对 output 根）。"""
    fn = (image_names or {}).get(asset["id"]) or f"{asset['name']}.png"
    return f"{title}/资产图/{fn}"


def _add_ref_pool(builder: "CanvasBuilder", title: str, asset_order: list,
                  image_names: dict, layout: dict) -> dict:
    """立参考图池：资产图按首次出现顺序塞进「多图载入」节点，满 9 张另起一个。

    返回 {资产 id: (节点 id, 输出槽下标)}，槽下标 0 起，对应节点上的 image1/image2…
    节点只按 images 里的顺序出图，所以「第几个输出 = 池里第几张」——
    某段要用第 1、4 张，就把 image1 / image4 分别拉线过去。
    """
    pool_x = float(layout.get("refPoolX") or -640)
    pool_row_h = float(layout.get("refPoolRowHeight") or 400)
    mapping = {}
    total = max(1, len(asset_order))
    for start in range(0, total, POOL_PER_NODE):
        chunk = asset_order[start:start + POOL_PER_NODE]
        imgs = [_asset_image_rel(title, a, image_names) for a in chunk]
        nid = builder.nid()
        builder.nodes.append({
            "id": nid,
            "type": "DramaMultiImageLoader",
            "pos": [round(pool_x, 1), round(start // POOL_PER_NODE * pool_row_h, 1)],
            "size": [430, 372],
            "flags": {},
            "order": len(builder.nodes),
            "mode": 0,
            "title": ("参考图 · 多图载入" if len(asset_order) <= POOL_PER_NODE
                      else f"参考图 · 多图载入 {start // POOL_PER_NODE + 1}"),
            "inputs": [],
            "outputs": [{"name": f"image{i + 1}", "type": "IMAGE", "links": []}
                        for i in range(POOL_PER_NODE)],
            "properties": {"cnr_id": "ComfyUI-Drama3Panel", "ver": "1.0.0",
                           "Node name for S&R": "DramaMultiImageLoader"},
            # 缩放 0 = 原尺寸（资产图本来就是出图尺寸，缩放会把参考图糊掉）
            "widgets_values": [json.dumps(imgs, ensure_ascii=False), 0.0, 32],
            "widgets_values_named": {"images": json.dumps(imgs, ensure_ascii=False),
                                     "scale": 0.0, "align": 32},
        })
        for k, asset in enumerate(chunk):
            mapping[asset["id"]] = (nid, k)
        dbg("建图", f"参考图池节点 id={nid} 装 {len(imgs)} 张：{imgs}")
    return mapping


def _pool_link(builder: "CanvasBuilder", pool: dict, asset_id: str,
               target_id: int, target_slot: int) -> int:
    """把池里某个资产的输出连到目标节点的输入槽，并把连线记回该输出口（画布 JSON 要对称）。"""
    node_id, slot = pool[asset_id]
    lid = builder.link(node_id, slot, target_id, target_slot, "IMAGE")
    for node in builder.nodes:
        if node["id"] == node_id:
            out = node["outputs"][slot]
            out["links"] = list(out["links"] or []) + [lid]
            break
    return lid


def build_video_workflow(bp: Blueprint, title: str, segments: list, assets_by_id: dict,
                         params: dict, image_names: dict, layout: dict) -> dict:
    """视频画布：左侧一个「多图载入」节点装全部资产图，右侧每段一个蓝图。

    同一个资产只进池一次（按首次出现顺序），哪段要用就从对应输出口拉线。
    """
    builder = CanvasBuilder(title)
    cell_h = float(layout.get("assetCellHeight") or 560)
    gap = float(layout.get("videoCellGap") or 60)

    # 1) 先解析每段参考图，并按资产去重（保持首次出现顺序）
    seg_refs = []
    asset_order, seen = [], set()
    for seg in segments:
        refs = [assets_by_id[rid] for rid in (seg.get("refs") or []) if rid in assets_by_id]
        if not refs:
            raise ComfyError(f"段落 {seg.get('id')} 没有挂到任何资产参考图，H3 会拿占位图跑")
        seg_refs.append((seg, refs))
        for asset in refs:
            if asset["id"] not in seen:
                seen.add(asset["id"])
                asset_order.append(asset)

    # 2) 资产参考图池：最左一列放「多图载入」节点，资产图按首次出现顺序装进去，
    #    9 张一个节点，供所有段共用（用户 2026-12-06：图片载入统一用多图载入节点）。
    #    视频工作流一律不加分组框（用户 2026-12-04 要求）：组框会跟着画布重绘，节点一多就卡，
    #    而且分组位置写死在 JSON 里，节点尺寸一变还容易错位。
    pool = _add_ref_pool(builder, title, asset_order, image_names, layout)
    dbg("建图", f"参考图池：{len(asset_order)} 个资产装进 "
               f"{-(-len(asset_order) // POOL_PER_NODE)} 个「多图载入」节点")

    # 3) 逐段摆蓝图实例，参考图从池里连线过来
    ref_slots = bp.input_names["refs"]
    for idx, (seg, refs) in enumerate(seg_refs):
        if len(refs) > len(ref_slots):
            raise ComfyError(f"段落 {seg.get('id')} 挂了 {len(refs)} 张参考图，"
                             f"蓝图 {bp.name} 只有 {len(ref_slots)} 个参考图口")
        # 段落编号 PT01E01 = 第 1 部分第 1 段，落盘就是 视频/PT01E01.mp4
        seg_id = seg.get("id") or f"PT{int(seg.get('ep') or 1):02d}E{idx + 1:02d}"
        x, y = 0, idx * (cell_h + gap)

        values = _values_for_video(bp, seg["prompt"], seg, params)
        inst = builder.add_instance(bp, values, (x, y), (520, 480))

        used = []
        for k, asset in enumerate(refs):
            name = ref_slots[k]
            slot_index = next((i for i, s in enumerate(inst.get("inputs") or [])
                               if s.get("name") == name), None)
            if slot_index is None:
                raise ComfyError(f"蓝图 {bp.name} 没有参考图输入 {name}")
            lid = _pool_link(builder, pool, asset["id"], inst["id"], slot_index)
            inst["inputs"][slot_index]["link"] = lid
            used.append(asset["name"])

        save_id = builder.nid()
        lid = builder.link(inst["id"], 0, save_id, 0, "VIDEO")
        inst["outputs"][0]["links"] = [lid]
        # 用短剧面板的「视频保存」节点：直接写 output/<剧名>/视频/<PT01E01>.mp4，
        # 同名覆盖、文件名固定，跑完不用再下载搬运；节点上还能常驻回放这一段。
        builder.nodes.append({
            "id": save_id,
            "type": "DramaSaveVideo",
            "pos": [round(x + 580, 1), round(y + 8, 1)],
            "size": [380, 340],
            "flags": {},
            "order": len(builder.nodes),
            "mode": 0,
            "title": f"{seg_id} · {seg.get('title') or ''}".strip(" ·"),
            "inputs": [{"name": "video", "type": "VIDEO", "link": lid}],
            "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
            "properties": {"cnr_id": "ComfyUI-Drama3Panel", "ver": "1.0.0",
                           "Node name for S&R": "DramaSaveVideo"},
            "widgets_values": [title, seg_id, "mp4"],
            "widgets_values_named": {"project": title, "name": seg_id, "format": "mp4"},
        })
        dbg("建图", f"{seg_id} 参考图={used}")
    dbg("建图", f"视频画布完成：{len(segments)} 段，{len(asset_order)} 张参考图，"
               f"{len(builder.nodes)} 个节点")
    return builder.workflow()


def latent_rel(title: str, seg_id: str) -> str:
    """一采 latent 在 ComfyUI output 下的相对路径。

    一采的 AVLatentSave.save_path 和二采的 AVLatentLoad.load_path 都填这一串，
    前者精确写这个文件、后者精确读这个文件，中间不靠"最新一份"猜。
    """
    return f"{title}/latent/{seg_id}.avlatent"


def build_two_pass_workflow(bp: Blueprint, title: str, segments: list, assets_by_id: dict,
                            params: dict, image_names: dict, layout: dict, stage: str,
                            bp2: Blueprint = None, params2: dict = None) -> dict:
    """两段式视频画布。

    stage="first"  兼容旧格式：只建一采
    stage="second" 兼容旧格式：只建二采
    stage="both"   一采 + 二采建在**同一张画布**（用户 2026-12-06 要求）：
                   共用一组参考图池，左列一采、右列二采，逐段上下对齐；
                   二采节点默认静音(mode=2)，跑完一采再激活；
                   一采/二采各自挂「视频保存」，文件名分别带 _一采 / _二采，
                   节点标题也带「一采」「二采」，一眼能分辨。
    """
    if stage not in ("first", "second", "both"):
        raise ComfyError(f"两段式 stage 只能是 first / second / both，收到 {stage!r}")
    if stage == "both" and (bp2 is None or params2 is None):
        raise ComfyError("stage=both 必须同时传一采蓝图+参数、二采蓝图+参数")

    builder = CanvasBuilder(title)
    cell_h = float(layout.get("assetCellHeight") or 560)
    gap = float(layout.get("videoCellGap") or 60)
    dbg("建图", f"两段式 stage={stage} 开始，段数={len(segments)}")

    seg_refs = []
    asset_order, seen = [], set()
    for seg in segments:
        refs = [assets_by_id[rid] for rid in (seg.get("refs") or []) if rid in assets_by_id]
        if not refs:
            raise ComfyError(f"段落 {seg.get('id')} 没有挂到任何资产参考图，H3 会拿占位图跑")
        seg_refs.append((seg, refs))
        for asset in refs:
            if asset["id"] not in seen:
                seen.add(asset["id"])
                asset_order.append(asset)

    # 参考图池：两采共用一组「多图载入」节点（资产图按首次出现顺序装，9 张一个节点），
    # 同一张画布上不会出现两组重复的加载节点。
    pool = _add_ref_pool(builder, title, asset_order, image_names, layout)
    dbg("建图", f"参考图池 {len(asset_order)} 个资产（两采共用，"
               f"{-(-len(asset_order) // POOL_PER_NODE)} 个「多图载入」节点）")

    def add_pass(pass_bp, pass_params, pass_stage, x_base, tag, mode):
        """往当前画布加一批节点：一段一个蓝图实例 + 一个视频保存节点。"""
        slots = pass_bp.input_names["refs"]
        for idx, (seg, refs) in enumerate(seg_refs):
            if len(refs) > len(slots):
                raise ComfyError(f"段落 {seg.get('id')} 挂了 {len(refs)} 张参考图，"
                                 f"蓝图 {pass_bp.name} 只有 {len(slots)} 个参考图口")
            seg_id = seg.get("id") or f"PT{int(seg.get('ep') or 1):02d}E{idx + 1:02d}"
            rel = latent_rel(title, seg_id)
            x, y = x_base, idx * (cell_h + gap)
            values = _values_for_video(pass_bp, seg["prompt"], seg, pass_params,
                                       latent_rel=rel, stage=pass_stage)
            inst = builder.add_instance(pass_bp, values, (x, y), (520, 480))
            inst["title"] = f"{seg_id} · {tag}" + (f" {seg['title']}" if seg.get("title") else "")
            inst["mode"] = mode
            dbg("建图", f"{seg_id} {tag}实例 id={inst['id']} x={x} mode={mode}")

            used = []
            for k, asset in enumerate(refs):
                name = slots[k]
                slot_index = next((i for i, s in enumerate(inst.get("inputs") or [])
                                   if s.get("name") == name), None)
                if slot_index is None:
                    raise ComfyError(f"蓝图 {pass_bp.name} 没有参考图输入 {name}")
                lid = _pool_link(builder, pool, asset["id"], inst["id"], slot_index)
                inst["inputs"][slot_index]["link"] = lid
                used.append(asset["name"])

            # 一采也挂视频保存：文件名/节点名带「一采」，二采带「二采」，一眼能分辨。
            save_id = builder.nid()
            lid = builder.link(inst["id"], 0, save_id, 0, "VIDEO")
            inst["outputs"][0]["links"] = [lid]
            suffix = "_一采" if pass_stage == "first" else "_二采"
            save_name = f"{seg_id}{suffix}"
            builder.nodes.append({
                "id": save_id,
                "type": "DramaSaveVideo",
                "pos": [round(x + 580, 1), round(y + 8, 1)],
                "size": [380, 340],
                "flags": {},
                "order": len(builder.nodes),
                "mode": mode,
                "title": f"{seg_id} · {tag}" + ("预览" if pass_stage == "first" else "成片"),
                "inputs": [{"name": "video", "type": "VIDEO", "link": lid}],
                "outputs": [{"name": "video", "type": "VIDEO", "links": None}],
                "properties": {"cnr_id": "ComfyUI-Drama3Panel", "ver": "1.0.0",
                               "Node name for S&R": "DramaSaveVideo"},
                "widgets_values": [title, save_name, "mp4"],
                "widgets_values_named": {"project": title, "name": save_name, "format": "mp4"},
            })
            dbg("建图", f"{seg_id} {tag}保存节点 id={save_id} 文件名={save_name}")

    def add_frame(tag: str, x_base: float, color: str, hint: str) -> None:
        """给一采 / 二采各圈一个分组框：整列（含最右边的保存节点）一眼看全。

        二采默认静音会整列变灰，没框的时候容易被当成「二采没有保存节点」。
        """
        if not seg_refs:
            return
        width = 520 + 60 + 380 + 80
        height = len(seg_refs) * (cell_h + gap) - gap + 120
        builder.add_group(f"{tag} · {hint}", [x_base - 40, -80, width, height], color)

    def add_note(text: str, pos, size=(980, 210), bg="#2b3240", color="#1b2026") -> None:
        """画布上的说明便签（MarkdownNote）。展开成 API 图时会被跳过（UI_ONLY_TYPES）。"""
        nid = builder.nid()
        builder.nodes.append({
            "id": nid,
            "type": "MarkdownNote",
            "pos": [round(pos[0], 1), round(pos[1], 1)],
            "size": [size[0], size[1]],
            "flags": {},
            "order": len(builder.nodes),
            "mode": 0,
            "title": "怎么看这一列",
            "properties": {},
            "inputs": [],
            "outputs": [],
            "color": bg,
            "bgcolor": color,
            "widgets_values": [text],
        })

    if stage in ("first", "both"):
        add_pass(bp, params, "first", 0, "一采", 0)
        if stage == "both":
            add_frame("一采", 0, "#3f789e", "只存 latent，先跑这一列")
    if stage in ("second", "both"):
        # 合并画布时二采默认静音：用户手动点运行只会先跑一采，符合执行顺序；
        # 技能跑二采时会用 show_canvas.stage 激活二采、静音一采。
        add_pass(bp2 or bp, params2 or params, "second", 1100, "二采",
                 2 if stage == "both" else 0)
        if stage == "both":
            add_frame("二采", 1100, "#8a6f4f", "出成片（默认静音，跑二采时自动开；最右是保存节点）")

    if stage == "both":
        add_note(
            "### ① 一采（只把 latent 存下来）\n"
            "- **这一列默认就是开的**，点「运行」只会跑它，二采列静音、不会跟着跑。\n"
            "- 跑完：`视频/PT01E01_一采.mp4`（预览）+ `latent/PT01E01.avlatent`（二采要读的那份）。\n"
            "- 想调参考图/提示词，改这一列的蓝图实例就行。",
            (-40, -330))
        add_note(
            "### ② 二采（读 latent 出成片，**默认静音**）\n"
            "- 整列是灰色 + 角标 `MuteD` 是**正常状态**，不是坏了、也不是没有保存节点。\n"
            "- **直接点「运行」只会跑一采**，二采不会动——这是刻意的执行顺序。\n"
            "- 要手动跑二采：框选**这一整列**（蓝图实例 + 最右边的「二采成片」保存节点）→ 右键 Unmute（Ctrl+M）→ 再点运行；跑完建议再 Ctrl+M 静音回去。\n"
            "- 只选中某个静音节点点运行，会提示「工作流未包含任何输出节点」——那是整列被静音了，不是保存节点的问题。\n"
            "- 用技能跑（`videos --stage second`）会自动切换，不用手点。",
            (1100, -330))

    dbg("建图", f"两段式 {stage} 画布完成：{len(builder.nodes)} 节点 / "
               f"{len(builder.subgraphs)} 子图 / {len(builder.links)} 连线")
    return builder.workflow()

# --------------------------------------------------------------------------- #
# 4. 子图展开：UI 工作流 -> API prompt
# --------------------------------------------------------------------------- #
def _fallback_named(node) -> dict:
    names = [i["widget"]["name"] for i in node.get("inputs", []) if i.get("widget")]
    return dict(zip(names, node.get("widgets_values") or []))


def _widget_values(node) -> dict:
    named = node.get("widgets_values_named")
    if named is None:
        named = _fallback_named(node)
    clean = {}
    for key, val in named.items():
        if key.startswith("$"):
            continue
        clean[key] = val
    return clean


def _set_input(inputs: dict, name: str, value) -> None:
    """写一个输入。

    自动扩展输入（Autogrow）保持扁平键 `values.a`：ComfyUI 前端导出的 API 图就是这个形状
    （实测 graphToPrompt 给的是 `"values.a": ["4:135", 0]`），服务端自己会收成字典。
    """
    inputs[name] = value


def expand_workflow(ui: dict, return_map: bool = False):
    """把带子图实例的画布工作流转成 ComfyUI /prompt 要的扁平 API 图。

    return_map=True 时额外返回 {顶层节点 id: API 节点 id}，用来把执行结果对回画布节点。
    """
    defs = {sg["id"]: sg for sg in (ui.get("definitions") or {}).get("subgraphs") or []}
    top_links = {}
    for item in ui.get("links") or []:
        top_links[item[0]] = {"id": item[0], "origin_id": item[1], "origin_slot": item[2],
                              "target_id": item[3], "target_slot": item[4], "type": item[5]}
    by_id = {n["id"]: n for n in ui.get("nodes") or []}

    api = {}
    counter = [0]

    def new_id() -> str:
        counter[0] += 1
        return str(counter[0])

    out_map = {}      # (top_node_id, slot) -> [api_id, slot]
    node_map = {}     # 顶层节点 id -> API 节点 id
    pending = []      # (api_id, input_name, ("top", link_id))
    expanded = []     # 已处理的顶层节点，便于调试

    for node in ui.get("nodes") or []:
        typ = node.get("type")
        if typ in UI_ONLY_TYPES:
            continue
        if typ in PASSTHROUGH_TYPES:
            continue
        if node.get("mode") in (2, 4):
            dbg("展开", f"跳过被静音/旁路的节点 {node['id']}（mode={node.get('mode')}）")
            continue
        if typ in defs:
            sg = defs[typ]
            inst_vals = _widget_values(node)
            inst_inputs = {i.get("name"): i for i in node.get("inputs") or []}
            idmap = {}
            for inner in sg.get("nodes") or []:
                if inner.get("type") in UI_ONLY_TYPES or inner.get("mode") in (2, 4):
                    continue
                idmap[inner["id"]] = new_id()
            # 子图内被静音/旁路（mode=2/4）的节点：ComfyUI 服务端会把该节点的输入
            # 按类型透传到输出；展开成扁平 API 图时必须把指向它的连线短路到真正上游，
            # 否则下游节点的必填输入会丢失（如预览节点的 model）。
            bypassed = {}
            for inner in sg.get("nodes") or []:
                if inner.get("mode") in (2, 4):
                    bypassed[inner["id"]] = inner
            sg_tgt_links = {}
            for l in sg.get("links") or []:
                sg_tgt_links.setdefault(l.get("target_id"), []).append(l)

            def resolve_inner_origin(oid, oslot, _seen=None):
                """把子图内连线来源解析到真正上游；旁路节点按类型把输入透传到输出。"""
                _seen = set() if _seen is None else _seen
                if oid in _seen:
                    return None
                _seen.add(oid)
                if oid in bypassed:
                    bnode = bypassed[oid]
                    out_type = None
                    outs = bnode.get("outputs") or []
                    if oslot < len(outs):
                        out_type = outs[oslot].get("type")
                    in_link_id = None
                    for inp in (bnode.get("inputs") or []):
                        if out_type and inp.get("type") != out_type:
                            continue
                        if inp.get("link") is not None:
                            in_link_id = inp.get("link")
                            break
                    if in_link_id is None:
                        return None
                    for l in sg_tgt_links.get(oid, []):
                        if l.get("id") == in_link_id:
                            return resolve_inner_origin(l.get("origin_id"), l.get("origin_slot"), _seen)
                    return None
                if oid == -10:
                    return ("subgraph_input", oslot)
                if oid in idmap:
                    return [idmap[oid], oslot]
                return None
            shells = {}
            for inner in sg.get("nodes") or []:
                if inner["id"] not in idmap:
                    continue
                shells[inner["id"]] = inner
                api[idmap[inner["id"]]] = {
                    "class_type": inner["type"],
                    "inputs": _widget_values(inner),
                    "_meta": {"title": inner.get("title") or inner["type"]},
                }
            for link in sg.get("links") or []:
                tgt = link.get("target_id")
                if tgt == -20:
                    out_map[(node["id"], link.get("origin_slot", 0))] = [
                        idmap[link["origin_id"]], link.get("origin_slot", 0)]
                    continue
                if tgt not in shells:
                    continue
                target_inner = shells[tgt]
                in_name = target_inner["inputs"][link["target_slot"]]["name"]
                aid = idmap[tgt]
                origin = link.get("origin_id")
                if origin == -10:
                    sgin = sg["inputs"][link["origin_slot"]]
                    pin = inst_inputs.get(sgin["name"])
                    link_id = pin.get("link") if pin else None
                    if link_id:
                        pending.append((aid, in_name, ("top", link_id)))
                    else:
                        _set_input(api[aid]["inputs"], in_name, inst_vals.get(sgin["name"]))
                elif origin in bypassed:
                    src = resolve_inner_origin(origin, link.get("origin_slot", 0))
                    if isinstance(src, list):
                        _set_input(api[aid]["inputs"], in_name, src)
                        dbg("展开", f"旁路透传 {origin}→{tgt}.{in_name} 短路到 {src}")
                    else:
                        dbg("展开", f"⚠ 旁路 {origin} 无法透传，{tgt}.{in_name} 留空")
                elif origin in idmap:
                    _set_input(api[aid]["inputs"], in_name, [idmap[origin], link.get("origin_slot", 0)])
            expanded.append((node["id"], len(idmap)))
        else:
            aid = new_id()
            api[aid] = {"class_type": typ, "inputs": _widget_values(node),
                        "_meta": {"title": node.get("title") or typ}}
            node_map[node["id"]] = aid
            for slot in range(len(node.get("outputs") or []) or 1):
                out_map[(node["id"], slot)] = [aid, slot]

    def resolve(node_id, slot):
        node = by_id.get(node_id)
        if node and node.get("type") in PASSTHROUGH_TYPES:
            in_link = (node.get("inputs") or [{}])[0].get("link")
            if in_link is None:
                return None
            link = top_links.get(in_link)
            return resolve(link["origin_id"], link["origin_slot"]) if link else None
        return out_map.get((node_id, slot))

    # 顶层连线：写进普通节点的输入
    for link in top_links.values():
        tgt = link["target_id"]
        node = by_id.get(tgt)
        if not node or node.get("type") in defs or node.get("type") in UI_ONLY_TYPES:
            continue
        if node.get("type") in PASSTHROUGH_TYPES:
            continue
        src = resolve(link["origin_id"], link["origin_slot"])
        if not src:
            dbg("展开", f"⚠ 连线 {link['id']} 的来源没解析出来，目标 {tgt}")
            continue
        in_name = node["inputs"][link["target_slot"]]["name"]
        self_ref = out_map.get((tgt, 0))
        if not self_ref:
            dbg("展开", f"⚠ 目标节点 {tgt} 没有 API 节点")
            continue
        _set_input(api[str(self_ref[0])]["inputs"], in_name, [str(src[0]), src[1]])

    # 顶层连线：进子图实例的，转成子图内部目标
    for aid, in_name, how in pending:
        link = top_links.get(how[1])
        if not link:
            continue
        src = resolve(link["origin_id"], link["origin_slot"])
        if not src:
            dbg("展开", f"⚠ 子图输入连线 {how[1]} 来源没解析出来")
            continue
        _set_input(api[aid]["inputs"], in_name, [str(src[0]), src[1]])

    dbg("展开", f"API 图节点数={len(api)}；顶层节点展开={expanded}")
    return (api, node_map) if return_map else api


def prune_unknown_inputs(api: dict, oi: dict) -> dict:
    """按 object_info 把节点不认识的输入键去掉，只留服务端真要的。

    画布 JSON 里带一些 UI 私有 widget（比如 LoadImage 的 upload、SaveVideo 的 format.codec），
    原样提交会被服务端当多余参数；这里统一清一遍。自动扩展输入（values.a）保留成字典。
    """
    removed = 0
    for node in api.values():
        ctype = node.get("class_type")
        spec = (oi.get(ctype) or {}).get("input") or {}
        known = set(spec.get("required") or {}) | set(spec.get("optional") or {}) | set(spec.get("hidden") or {})
        if not known:
            continue
        for key in list(node["inputs"]):
            if key in known:
                continue
            # 自动扩展输入是扁平键 `values.a`，父名认了就保留
            if "." in key and key.split(".", 1)[0] in known:
                continue
            del node["inputs"][key]
            removed += 1
    dbg("清理", f"去掉 {removed} 个 UI 私有输入")
    return api


def validate_api(api: dict, oi: dict) -> list:
    """对着 object_info 做静态校验，返回错误列表（空 = 通过）。"""
    errors = []
    for nid, node in api.items():
        ctype = node.get("class_type")
        if ctype not in oi:
            errors.append(f"节点 {nid}: 类型 {ctype} 不在 ComfyUI 里")
            continue
        spec = oi[ctype].get("input") or {}
        required = spec.get("required") or {}
        for name, rule in required.items():
            # COMFY_AUTOGROW_V3 是自动增长的动态端口（如 QwenImage21 的 images 参考图），
            # 一个都不连是合法的（纯文生图无需参考图），不能当缺必填报错。
            _want_type = rule[0] if isinstance(rule, list) and rule else None
            if isinstance(_want_type, str) and "AUTOGROW" in _want_type:
                continue
            if name not in node["inputs"]:
                has_children = any(k.startswith(f"{name}.") for k in node["inputs"])
                if has_children:
                    continue
                errors.append(f"节点 {nid}({ctype}): 缺必填输入 {name}")
                continue
            want = rule[0] if isinstance(rule, list) and rule else None
            want = "COMBO" if isinstance(want, list) else want
            val = node["inputs"][name]
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                src = api.get(val[0])
                if not src:
                    errors.append(f"节点 {nid}({ctype}).{name}: 连到不存在的节点 {val[0]}")
                    continue
                outs = oi[src["class_type"]].get("output") or []
                got = outs[val[1]] if val[1] < len(outs) else None
                if got and want and got != "*" and want != "*" and got != want:
                    errors.append(f"节点 {nid}({ctype}).{name}: 要 {want}，上游给的是 {got}")
            else:
                opts = rule[1] if len(rule) > 1 and isinstance(rule[1], dict) else {}
                if want == "COMBO" and opts.get("options") and val not in opts["options"]:
                    errors.append(f"节点 {nid}({ctype}).{name}: 取值 {val!r} 不在枚举里")
                if want in ("INT", "FLOAT") and opts.get("min") is not None and isinstance(val, (int, float)):
                    _max = opts.get("max")
                    if val < opts["min"] or (_max is not None and val > _max):
                        errors.append(f"节点 {nid}({ctype}).{name}: {val} 超出范围 "
                                      f"[{opts.get('min')}, {_max}]")
    return errors


# --------------------------------------------------------------------------- #
# 5. 参数换算
# --------------------------------------------------------------------------- #
def parse_size(text: str):
    """'1280x720' / '1280*720' / '1280×720' -> (1280, 720)"""
    if not text:
        return None
    norm = text.lower().replace("×", "x").replace("*", "x").replace(" ", "")
    if "x" not in norm:
        return None
    a, b = norm.split("x", 1)
    try:
        return int(a), int(b)
    except ValueError:
        return None


def _ratio_value(option: str):
    head = option.split("(")[0].strip()
    if ":" in head:
        a, b = head.split(":", 1)
        try:
            return float(a) / float(b)
        except (ValueError, ZeroDivisionError):
            return None
    return None


def ratio_from_size(width: int, height: int, options: list) -> str:
    want = width / height
    best, best_delta = None, 1e9
    for opt in options:
        val = _ratio_value(opt)
        if val is None:
            continue
        delta = abs(val - want)
        if delta < best_delta:
            best, best_delta = opt, delta
    return best or "1:1 (Square)"


def megapixels_from_size(width: int, height: int) -> float:
    return round(width * height / 1_000_000.0, 2)
