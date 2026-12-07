"""把建好的工作流直接铺到 ComfyUI 画布上显示。

为什么要有这一步：
    只把 JSON 写进 ComfyUI 的 workflows 目录，它只会躺在左侧「工作流」列表里，
    用户还得自己去翻、自己点开。用户要的是「一跑完，画布上就出现这张图」。

怎么做的：
    用 playwright-cli 驱动一个有头的浏览器窗口打开 ComfyUI，然后在前端页面里：
      1) 关掉已打开的工作流标签（避免越攒越多）
      2) fetch 刚写进去的工作流 JSON
      3) app.loadGraphData() 载入 -> ComfyUI 自己会新建一个工作流标签并铺开节点
      4) 把标签名改成剧名
      5) 算一次包围盒，把视图缩放到刚好装下整张图

依赖：
    playwright-cli（本机已装，就在 ~/.workbuddy/binaries/node 下）+ Edge/Chrome。
    找不到就只打印一句提示，不影响出图与落盘。

调试：
    设环境变量 DRAMA_V3_DEBUG=1 会打印每一步的原始返回。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import time

SESSION = "drama-v3"
DEFAULT_TIMEOUT = 90

# --------------------------------------------------------------------------- #
# 为什么用「独立浏览器 + CDP 附着」而不是 playwright open
#
# 实测（2026-12-03）：playwright-cli open 出来的窗口是 CLI 进程的**子进程**，
# 每条命令跑完 CLI 退出，浏览器就跟着被回收。`--idle-timeout 0` 只管「多久没操作
# 自动关」，管不了进程退出时的连带清理 —— 所以技能一结束窗口就没了，用户已经为此
# 提过两次。
#
# 现在改成：用独立 Edge 放出去（WMI 起进程，父级是系统服务，跟本进程树和 job
# 都无关），开 --remote-debugging-port；playwright 只用 `attach --cdp` 连上去操作。
# attach 的浏览器默认永不 detach，CLI 退出它照样活着。
# 结果：窗口从开起来就一直存在，只有用户自己点关闭才会消失。
#
# 2026-12-04 再修一次：`cmd /c start` 起出来的进程仍在本任务的 job 里，agent 收工
# kill job 时浏览器被连坐关掉（用户第三次反馈同一个问题）。改 WMI 起进程后彻底断开。
# --------------------------------------------------------------------------- #
CDP_PORT = 9222
CDP_URL = f"http://127.0.0.1:{CDP_PORT}"
EDGE_PROFILE = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "drama-v3-edge")

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def dbg(step: str, msg) -> None:
    # `drama_v3.py --debug` 会置 os.environ['DRAMA_V3_DEBUG']='1'，两个脚本共用这一个开关。
    if os.environ.get("DRAMA_V3_DEBUG") == "1":
        print(f"[调试][show {step}] {msg}")


class ShowError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# 调 playwright-cli
# --------------------------------------------------------------------------- #
def _resolve_cli():
    """返回 (node, js) 或 (shim, None)。

    Windows 下 playwright-cli 是 .cmd 壳，subprocess 不能直接执行，所以优先
    找到它背后的 node 脚本，用 `node xxx.js ...` 调，参数不用拼引号。
    """
    exe = shutil.which("playwright-cli")
    if not exe:
        return None, None
    base = os.path.dirname(exe)
    js = os.path.join(base, "node_modules", "@playwright", "cli", "playwright-cli.js")
    node = os.path.join(base, "node.exe") if os.name == "nt" else os.path.join(base, "node")
    if not os.path.isfile(node):
        node = shutil.which("node")
    if os.path.isfile(js) and node:
        return node, js
    return exe, None


def _run(args, timeout=DEFAULT_TIMEOUT):
    node, js = _resolve_cli()
    if not node:
        raise ShowError("找不到 playwright-cli")
    if js:
        cmd = [node, js] + args
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    else:
        cmd = [node] + args
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, shell=True)
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    return proc.returncode, out, err


def _session_state() -> dict:
    """看一眼那个受控窗口还在不在、页面在哪。

    返回 {alive, href, ready}：
      alive  能不能 eval（浏览器进程 + 页面都还在）
      href   当前地址（判断是不是被导航到了别处）
      ready  页面里 ComfyUI 的 app 是否已就绪
    """
    js = ("() => JSON.stringify({href: location.href,"
          " ready: !!(window.app && window.app.graph)})")
    try:
        raw = _unwrap(_eval(js, timeout=25))
        info = json.loads(raw)
        return {"alive": True, "href": info.get("href") or "",
                "ready": bool(info.get("ready"))}
    except Exception as err:  # noqa: BLE001
        dbg("session", f"探测失败：{err}")
        return {"alive": False, "href": "", "ready": False}


def _has_session() -> bool:
    """只判断能不能在这个窗口里执行 JS，不负责开窗口。"""
    code, out, _ = _run(["-s=" + SESSION, "eval", "() => 1"])
    return code == 0 and "### Result" in out


NO_COMFY = ("ComfyUI 没在运行（{addr} 连不上）。请先启动 ComfyUI，"
            "等浏览器能打开它之后我再接着跑 —— 不会先开一个空窗口干等。")


def _http_alive(addr: str, timeout: float = 4.0) -> bool:
    """ComfyUI 服务本身活没活（跟浏览器窗口无关）。"""
    import urllib.request
    for path in ("/system_stats", "/queue"):
        try:
            with urllib.request.urlopen(addr.rstrip("/") + path, timeout=timeout) as resp:
                if resp.status == 200:
                    return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _cdp_alive(timeout: float = 3.0) -> bool:
    """那个独立浏览器进程还活着吗（读它的 CDP 端口）。"""
    import urllib.request
    try:
        with urllib.request.urlopen(CDP_URL + "/json/version", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


def _find_browser() -> str:
    for path in BROWSER_CANDIDATES:
        if os.path.isfile(path):
            return path
    return ""


def _launch_detached(url: str) -> None:
    """把浏览器放到本进程之外启动，技能怎么退出都带不走它。

    2026-12-04 修正（用户第三次反馈「技能停止，窗口又关了」）：
    原来用 `cmd /c start`，进程父级虽然是 cmd，但仍在**同一个 job 对象**里。
    agent 侧结束任务时会 kill 整个 job，浏览器被连坐关掉 —— 所以看着像
    「技能一停窗口就没了」。改成 WMI `Win32_Process.Create` 起进程：
    父进程是 WmiPrvSE.exe，既不在本进程树、也不在 job 里，kill job 碰不到它。
    """
    exe = _find_browser()
    if not exe:
        raise ShowError("找不到 Edge / Chrome，没法打开画布窗口")
    os.makedirs(EDGE_PROFILE, exist_ok=True)
    args = [exe,
            f"--remote-debugging-port={CDP_PORT}",
            f"--user-data-dir={EDGE_PROFILE}",
            "--no-first-run", "--no-default-browser-check",
            "--disable-features=msEdgeSidebarV2",
            url]
    cmdline = subprocess.list2cmdline(args)
    dbg("launch", f"启动独立浏览器（WMI 脱离 job）：{exe} port={CDP_PORT}")

    if os.name == "nt":
        # here-string 塞命令行，规避多层引号转义；整段 utf-16le + base64 传给 powershell。
        script = (
            "$ErrorActionPreference='Stop'\n"
            "$cmd = @'\n" + cmdline + "\n'@\n"
            "try {\n"
            "  $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            "-Arguments @{CommandLine=$cmd}\n"
            "  Write-Output ('PID=' + $r.ProcessId)\n"
            "} catch {\n"
            "  Write-Output ('ERR=' + $_.Exception.Message)\n"
            "  exit 1\n"
            "}\n"
        )
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=40, text=True,
                encoding="utf-8", errors="replace")
            out = (proc.stdout or "").strip()
            dbg("launch", f"wmi rc={proc.returncode} out={out[:140]!r}")
        except Exception as err:  # noqa: BLE001
            out = ""
            dbg("launch", f"wmi 调用异常：{err}")

        if "PID=" not in out:
            # WMI 不可用（极少见）时退回 start；至少别让画布这一步整个失败。
            dbg("launch", "WMI 起进程没成功，退回 cmd /c start")
            subprocess.run(["cmd", "/c", "start", "", *args],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
    else:
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


def _wait_cdp(seconds: float = 30.0) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if _cdp_alive():
            return True
        time.sleep(0.6)
    return False


def _attach_cdp() -> bool:
    """连到那个独立浏览器上（不新建窗口）。"""
    code, out, err = _run(["-s=" + SESSION, "attach", "--cdp", CDP_URL], timeout=90)
    dbg("attach", f"code={code} out={out[:160]!r} err={err[:160]!r}")
    return code == 0


def _ensure_window(addr: str) -> str:
    """保证「就这一个」ComfyUI 窗口可用，且永远不被我们关掉。

    用户要求（2026-12-02、12-03 两次）：技能开的窗口一直留着，生图生视频共用它，
    只有用户自己关才算关；ComfyUI 没启动时先提醒，别开空窗口干等。

    判断顺序：
      1) 会话能 eval           -> 直接复用（不刷新页面，免得冲掉用户摆好的东西）
      2) 页面跑偏 / 没就绪     -> 同一窗口 goto 拉回
      3) eval 不通但 CDP 在    -> 重新 attach（浏览器一直活着，只是记录丢了）
      4) CDP 也不在（用户关了）-> 起一个新的独立浏览器，之后一直用它
    """
    base = addr.rstrip("/")
    st = _session_state()
    if st["alive"]:
        href = st["href"] or ""
        if not href.startswith(base) or not st["ready"]:
            if not _http_alive(base):
                raise ShowError(NO_COMFY.format(addr=base))
            dbg("session", f"窗口还在但页面是 {href or '(空)'}，拉回 {base}")
            code, out, err = _run(["-s=" + SESSION, "goto", base], timeout=90)
            if code != 0:
                dbg("session", f"goto 失败：{err[:160] or out[:160]}")
                time.sleep(1.5)
        _focus_tab(base)
        return "reuse"

    # 服务本身没起，先提醒，不开窗口
    if not _http_alive(base):
        raise ShowError(NO_COMFY.format(addr=base))

    # 会话记录没了，但浏览器进程可能还在 —— 重新连上，绝不新开
    if _cdp_alive():
        dbg("session", "浏览器进程还在（CDP 在），重新 attach")
        if _attach_cdp():
            st2 = _session_state()
            if st2["alive"] and not (st2["href"] or "").startswith(base):
                _run(["-s=" + SESSION, "goto", base], timeout=90)
            _focus_tab(base)
            return "attach"
        dbg("session", "attach 失败，按窗口已关闭处理")

    # 到这里说明窗口真的没了：要么用户关的，要么从没开过
    dbg("session", "窗口不在了，起一个独立的（这个不会被技能关掉）")
    _launch_detached(base)
    if not _wait_cdp(30):
        raise ShowError("浏览器起来了但调试端口没响应，请手动打开 "
                        f"{base} 后重试")
    for attempt in range(3):
        if _attach_cdp():
            _focus_tab(base)
            time.sleep(0.8)
            st3 = _session_state()
            if st3["alive"] and st3["ready"]:
                return "launch"
        dbg("session", f"第 {attempt + 1} 次 attach 还没就绪，等页面加载")
        time.sleep(2.0)
    raise ShowError(f"浏览器窗口已打开，但连不上页面，请手动确认 {base} 能正常打开")


def _focus_tab(base: str) -> bool:
    """切到 ComfyUI 那个标签页（浏览器里可能还开着别的页）。"""
    code, out, _ = _run(["-s=" + SESSION, "tab-list"], timeout=45)
    if code != 0:
        return False
    for line in out.splitlines():
        if base in line and "current" not in line:
            idx = line.split(":", 1)[0].strip().lstrip("- ")
            if idx.isdigit():
                c2, _, _ = _run(["-s=" + SESSION, "tab-select", idx], timeout=45)
                return c2 == 0
    return True



def _eval(js: str, timeout=DEFAULT_TIMEOUT) -> str:
    code, out, err = _run(["-s=" + SESSION, "eval", js], timeout=timeout)
    dbg("eval", f"code={code} out={out[:400]!r} err={err[:200]!r}")
    if code != 0 and not out.strip():
        raise ShowError(f"playwright-cli eval 失败：{err[:200] or out[:200]}")
    # 取 "### Result" 后面那一行（可能是带引号的 JSON 字符串）
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if line.strip() == "### Result" and i + 1 < len(lines):
            return lines[i + 1].strip()
    return out.strip()


def _unwrap(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"') and raw.endswith('"'):
        try:
            return json.loads(raw)
        except Exception:
            return raw.strip('"')
    return raw


# --------------------------------------------------------------------------- #
# 页面脚本
# --------------------------------------------------------------------------- #
def _load_js(file_path: str, title: str) -> str:
    """载入工作流：**按标签名找已有的，没有才新建一个**。

    用户 2026-12-04 的新要求：资产、视频各是一个**独立工作流**，跑完留在画布上
    供用户查看；**不许再抢用户当前那个标签**（旧做法是 `loadGraphData` 传
    activeWorkflow 原地替换，会把用户正在改的东西冲掉，标签名也被改成剧名）。

    同一部剧重跑时按标签名（filename / key）复用同一个标签，标签不会越攒越多。
    """
    f = json.dumps(file_path, ensure_ascii=False)
    t = json.dumps(title, ensure_ascii=False)
    return (
        "async () => {"
        "  for (let i = 0; i < 80 && !(window.app && window.app.graph); i++)"
        "    await new Promise(r => setTimeout(r, 250));"
        "  if (!(window.app && window.app.graph)) return 'ERR app-not-ready';"
        "  const w = window.app.extensionManager.workflow;"
        f"  const title = {t};"
        "  const open = w.openWorkflows || [];"
        "  const hit = open.find(x => (x.filename || '') === title"
        "                          || (x.key || '') === title + '.json') || null;"
        f"  const r = await fetch('/api/userdata/' + encodeURIComponent({f}));"
        "  if (!r.ok) return 'ERR fetch ' + r.status;"
        "  const j = await r.json();"
        "  await window.app.loadGraphData(j, true, true, hit || undefined);"
        "  if (!hit) { try { await w.renameWorkflow(w.activeWorkflow, title); } catch (e) {} }"
        "  const g = window.app.graph;"
        "  return JSON.stringify({ok: true, nodes: g._nodes.length, groups: g._groups.length,"
        "    reused: !!hit, clientId: (window.app.api && window.app.api.clientId) || null,"
        "    tab: (w.openWorkflows || []).map(x => x.key || x.filename)});"
        "}"
    )


UNIT_JS = (
    # 一次只让一个单元（一张资产图 / 一段视频）处于激活状态，其余单元静音（mode=2）。
    # 为什么：一条 prompt 里的多个分支由 ComfyUI 自己按拓扑调度，谁先跑完不受控
    # （实测 4 段视频里第 4 段第一个出片）。要求「从上到下、从左到右」就得分次提交。
    #
    # 关键：**不认脚本编的节点 id**。早先按 units 里的 save/inst id 匹配，
    # 画布载入后前端重新分配 id 时就一个都匹配不上 —— muted=0，四个单元一起提交
    # （实测资产画布提交了 8 个顶层节点、四张图一起重跑）。改成在前端现场求：
    # 找本图里所有 SaveImage/SaveVideo 节点 → 按列(x)优先、行(y)次之排序 →
    # 取第 idx 个 → 沿它的输入 link 找到上游实例节点。完全不依赖外部 id。
    "async () => {"
    "  const g = window.app.graph;"
    "  const saveType = __SAVE_TYPE__;"
    "  const mode = __MODE__;"          # 'one' 只留第 idx 个 / 'all' 全恢复
    "  const idx = __STEP__;"
    "  const saves = (g._nodes || []).filter(n => Array.isArray(saveType) ? saveType.includes(n.type) : n.type === saveType);"
    "  const colOf = n => Math.round((n.pos ? n.pos[0] : 0) / 200);"
    "  saves.sort((a, b) => (colOf(a) - colOf(b)) || ((a.pos ? a.pos[1] : 0) - (b.pos ? b.pos[1] : 0)));"
    "  if (!saves.length) return 'ERR no-unit';"
    # 坑（2026-12-04 实测）：新版前端把 graph.links 从数组换成了 Map，
    # 原来的 `(g.links || []).find(...)` 直接抛 TypeError: find is not a function，
    # eval 返回 '### Error ...' → 外面 json.loads 炸掉，整个 assets 卡在第一张。
    # 三种形态（Map / 数组 / 字典）都兼容，并且优先用 LiteGraph 自己的 getInputNode。
    "  const linkOf = lid => {"
    "    const L = g.links;"
    "    if (!L) return null;"
    "    if (typeof L.get === 'function') return L.get(lid) || L.get(Number(lid)) || null;"
    "    if (Array.isArray(L)) return L.find(l => l && l.id === lid) || null;"
    "    return L[lid] || null;"
    "  };"
    "  const upstream = n => {"
    "    try {"
    "      const u = n.getInputNode ? n.getInputNode(0) : null;"
    "      if (u && u.id != null) return u.id;"
    "    } catch (e) {}"
    "    const lid = n.inputs && n.inputs[0] ? n.inputs[0].link : null;"
    "    if (lid == null) return null;"
    "    const lk = linkOf(lid);"
    "    return lk && lk.origin_id != null ? lk.origin_id : null;"
    "  };"
    "  const units = saves.map(s => { const u = upstream(s); const r = [s.id]; if (u != null) r.push(u); return r; });"
    "  const all = new Set();"
    "  units.forEach(u => u.forEach(id => all.add(id)));"
    "  const keep = new Set(mode === 'all' ? [...all] : (units[idx] || []));"
    "  if (mode !== 'all' && !units[idx]) return 'ERR no-unit';"
    "  let muted = 0, restored = 0;"
    "  for (const n of g._nodes) {"
    "    if (!all.has(n.id)) continue;"
    "    const on = keep.has(n.id);"
    "    const want = on ? 0 : 2;"
    "    if (n.mode !== want) { n.mode = want; if (on) restored++; else muted++; }"
    "  }"
    "  g.setDirtyCanvas(true, true);"
    "  const t = saves[idx];"
    "  return JSON.stringify({step: idx, mode: mode, units: saves.length,"
    "    active: t ? (t.title || t.id) : null, muted: muted, restored: restored,"
    "    nodes: g._nodes.length});"
    "}"
)

# 兼容旧调用名
ACTIVATE_JS = UNIT_JS.replace("__MODE__", "'one'")
UNMUTE_JS = UNIT_JS.replace("__MODE__", "'all'")


QUEUE_JS = (
    # 关键：不要用 HTTP /api/prompt 提交。那条路的节点 id 是脚本自己展开时编的，
    # 和画布上（前端 loadGraphData 后重新分配的）id 对不上 —— 服务端照样跑、图照样出，
    # 但前端收到的 executing/progress/executed 消息里的 node_id 在画布上找不到对应节点，
    # 于是「当前跑到哪个节点」不高亮、跑完的图也挂不到 SaveImage 上。
    # 让前端自己 queuePrompt()，id 天然一致，进度和预览都正常。
    "async () => {"
    "  for (let i = 0; i < 40 && !(window.app && window.app.graph); i++)"
    "    await new Promise(r => setTimeout(r, 250));"
    "  if (!(window.app && window.app.graph)) return 'ERR app-not-ready';"
    "  const g = window.app.graph;"
    "  if (!g._nodes || !g._nodes.length) return 'ERR empty-canvas';"
    "  const api = window.app.api;"
    "  let pid = null;"
    "  const onQ = e => { const d = (e && e.detail) || {}; pid = d.prompt_id || d.promptId || pid; };"
    "  if (api && api.addEventListener) api.addEventListener('promptQueued', onQ);"
    "  try {"
    "    const r = await window.app.queuePrompt(0, 1);"
    "    if (r && (r.prompt_id || r.promptId)) pid = r.prompt_id || r.promptId;"
    "    if (r && r.node_errors && Object.keys(r.node_errors).length)"
    "      return 'ERR node_errors ' + JSON.stringify(r.node_errors).slice(0, 300);"
    "  } catch (e) {"
    "    if (api && api.removeEventListener) api.removeEventListener('promptQueued', onQ);"
    "    return 'ERR queue ' + String((e && (e.message || e)) || e).slice(0, 300);"
    "  }"
    "  if (api && api.removeEventListener) api.removeEventListener('promptQueued', onQ);"
    "  return JSON.stringify({ok: !!pid, prompt_id: pid, nodes: g._nodes.length});"
    "}"
)


FIT_JS = (
    "async () => {"
    "  const g = window.app.graph, c = window.app.canvas, cv = c.canvas;"
    "  const cw = cv.clientWidth || 1600, ch = cv.clientHeight || 860;"
    # 注意：子图卡的 getBounding() 在同一批节点上会返回同样的 y（渲染尺寸没跟上 pos），
    # 用它算包围盒会把整张图算矮、缩放算大，底部被裁。这里只用 pos + size。
    "  const box = n => {"
    "    const p = n.pos, s = n.size;"
    "    if (!p || !s || !(s[0] > 0) || !(s[1] > 0)) return null;"
    "    return [p[0], p[1], p[0] + s[0], p[1] + s[1]];"
    "  };"
    "  for (let i = 0; i < 50; i++) {"
    "    if (g._nodes.every(n => box(n))) break;"
    "    await new Promise(r => setTimeout(r, 200));"
    "  }"
    "  let a = [1e9, 1e9, -1e9, -1e9], hit = 0;"
    "  for (const n of g._nodes) {"
    "    const b = box(n);"
    "    if (!b) continue;"
    "    hit++;"
    "    a[0] = Math.min(a[0], b[0]); a[1] = Math.min(a[1], b[1]);"
    "    a[2] = Math.max(a[2], b[2]); a[3] = Math.max(a[3], b[3]);"
    "  }"
    "  if (!hit) return 'no-bounds';"
    "  const pad = 90, bw = a[2] - a[0], bh = a[3] - a[1];"
    "  const s = Math.min((cw - 2 * pad) / bw, (ch - 2 * pad) / bh, 1.0);"
    # 实测 ComfyUI 的坐标公式是 screen = (world + ds.offset) * ds.scale
    # （不是 offset + world*scale），所以 offset 要按 屏幕中心 - 世界中心 反算。
    # 居中而不是贴左上角：8 段竖排时图又高又窄，贴左上会在右边留一大片黑。
    "  c.ds.scale = s;"
    "  c.ds.offset = [cw / (2 * s) - (a[0] + a[2]) / 2, ch / (2 * s) - (a[1] + a[3]) / 2];"
    "  c.setDirty(true, true);"
    "  let probe = null;"
    "  try { probe = c.convertOffsetToCanvas([a[0], a[1]]); } catch (e) {}"
    "  return JSON.stringify({scale: +s.toFixed(2), nodes: hit, w: Math.round(bw), h: Math.round(bh),"
    "    cw: cw, ch: ch, probe: probe});"
    "}"
)


# --------------------------------------------------------------------------- #
# 对外入口
# --------------------------------------------------------------------------- #
def ensure_page(addr: str) -> dict:
    """只把 ComfyUI 页面开出来（或切回前台），不载入任何工作流。

    技能一开跑就调这个：用户要的是「技能一动，ComfyUI 页面就摆在眼前」，
    资产图、视频后面都在这同一个窗口里长出来。
    """
    base = addr.rstrip("/")
    how = _ensure_window(base)
    return {"ok": True, "how": how, "url": base}


def show(addr: str, file_name: str, title: str, settle: float = 2.0) -> dict:
    """把 workflows/<file_name> 铺到画布上显示。失败只抛 ShowError，调用方兜住。"""
    file_path = f"workflows/{file_name}"
    # 用户要求（2026-12-02 / 12-03）：这个窗口一直留着，生图、生视频都走同一个窗口，
    # 除非用户自己关掉浏览器，否则不许再开第二个。任何地方都不主动 close 它。
    how = _ensure_window(addr)
    dbg("open", "复用已有窗口（不重载页面）" if how == "reuse" else "新开了窗口，之后一直用它")

    first = _unwrap(_eval(_load_js(file_path, title)))
    dbg("load", first)
    if first.startswith("ERR"):
        # 常见于页面刚被 goto 拉回来、ComfyUI 前端还没加载完。
        # 刷新同一个窗口重试一次，还是不行才报错（绝不另开窗口）。
        dbg("load", f"首次载入失败（{first}），刷新同一窗口重试一次")
        _run(["-s=" + SESSION, "goto", addr.rstrip("/")], timeout=90)
        time.sleep(3.0)
        first = _unwrap(_eval(_load_js(file_path, title)))
        dbg("load", f"重试结果：{first}")
    if first.startswith("ERR"):
        raise ShowError(first)
    info = json.loads(first)
    if not info.get("nodes"):
        raise ShowError("画布上一个节点都没铺出来")

    time.sleep(settle)
    fit = _unwrap(_eval(FIT_JS))
    dbg("fit", fit)
    try:
        fit_info = json.loads(fit)
    except Exception:
        fit_info = {}

    return {"ok": True, "file": file_path, "nodes": info.get("nodes"),
            "groups": info.get("groups"), "tab": info.get("tab"),
            "reused": info.get("reused"), "client_id": info.get("clientId"),
            "view": fit_info}


def _server_ids(addr: str):
    """当前服务端知道的 prompt_id：队列里的排前面，历史里的排后面。"""
    import urllib.request
    base = addr.rstrip("/")
    queue_ids, hist_ids = [], []
    try:
        q = json.loads(urllib.request.urlopen(base + "/api/queue", timeout=6).read())
        for key in ("queue_running", "queue_pending"):
            for it in q.get(key) or []:
                queue_ids.append(str(it[1]))
    except Exception:
        pass
    try:
        h = json.loads(urllib.request.urlopen(base + "/api/history?max_items=30", timeout=6).read())
        hist_ids = [str(k) for k in h]
    except Exception:
        pass
    return queue_ids, hist_ids


def activate(units: list, idx: int) -> dict:
    """只留第 idx 个单元在跑，其余单元静音。

    units 只用来取保存节点类型（SaveImage / SaveVideo），顺序由前端按
    「列优先、列内从上到下」现场排，跟脚本建图顺序一致，不依赖脚本编的 id。
    """
    if not _has_session():
        raise ShowError("ComfyUI 页面没开着，没法按单元切换")
    save_type = (units[0] or {}).get("type") or "SaveImage"
    js = (ACTIVATE_JS
          .replace("__SAVE_TYPE__", json.dumps(save_type))
          .replace("__STEP__", str(int(idx))))
    raw = _unwrap(_eval(js))
    dbg("activate", raw)
    if raw.startswith("ERR"):
        raise ShowError(raw)
    return json.loads(raw)


def restore(units: list) -> dict:
    """把静音的单元全部恢复（mode=0），画布还原成完整样子。"""
    if not _has_session():
        return {}
    save_type = (units[0] or {}).get("type") or "SaveImage"
    js = (UNMUTE_JS
          .replace("__SAVE_TYPE__", json.dumps(save_type))
          .replace("__STEP__", "0"))
    raw = _unwrap(_eval(js))
    dbg("restore", raw)
    try:
        return json.loads(raw)
    except Exception:
        return {}


PASS_JS = (
    # 合并画布（一采+二采同图）专用：按节点标题里的「一采」/「二采」标记切 mode，
    # 一次只让当前阶段处于激活(mode=0)，另一阶段静音(mode=2)。
    # 参考图池节点标题没有这两字样，保持原样，两采共用。
    "async () => {"
    "  const want = __PASS__;"
    "  const g = window.app.graph;"
    "  let on = 0, off = 0;"
    "  for (const n of (g._nodes || [])) {"
    "    const t = n.title || '';"
    "    if (!t.includes('一采') && !t.includes('二采')) continue;"
    "    const keep = t.includes(want);"
    "    const m = keep ? 0 : 2;"
    "    if (n.mode !== m) { n.mode = m; if (keep) on++; else off++; }"
    "  }"
    "  g.setDirtyCanvas(true, true);"
    "  return JSON.stringify({pass: want, on: on, off: off, nodes: (g._nodes || []).length});"
    "}"
)


def stage(which: str) -> dict:
    """合并画布上只激活某一采：which = '一采' / '二采'，另一采静音。"""
    if which not in ("一采", "二采"):
        raise ShowError(f"stage 只能是 一采 / 二采，收到 {which!r}")
    if not _has_session():
        raise ShowError("ComfyUI 页面没开着，没法切换阶段")
    js = PASS_JS.replace("__PASS__", json.dumps(which, ensure_ascii=False))
    raw = _unwrap(_eval(js))
    dbg("stage", raw)
    if raw.startswith("ERR"):
        raise ShowError(raw)
    return json.loads(raw)


def restore() -> dict:
    """把画布静音状态复位到默认：一采激活、二采静音。

    技能跑完不调用的话，画布会停在「本次阶段开着、另一半静音」的状态：
    用户自己点运行要么重跑刚才那一采（以为是新的却不出新片），
    要么整图输出节点全静音 → 报「工作流未包含任何输出节点」。
    """
    info = stage("一采")
    dbg("stage", f"画布已复位（一采开 / 二采静音）：{info}")
    return info


def queue(addr: str = "http://127.0.0.1:8188") -> dict:
    """让 ComfyUI 前端提交**当前画布上的**工作流，返回 prompt_id。

    走前端提交而不是 HTTP，是为了让节点 id 和画布一致：进度高亮、SaveImage 预览、
    「当前跑到哪」全都依赖前端认得这些 id。

    坑：`app.queuePrompt()` 不保证把 prompt_id 返回给我们（实测拿到的是空的），
    所以提交前先记一份服务端已知的 id，提交后取差集认领新任务。
    """
    if not _has_session():
        raise ShowError("ComfyUI 页面没开着（show 没成功），无法用画布提交")

    q_before, h_before = _server_ids(addr)
    known = set(q_before) | set(h_before)

    raw = _unwrap(_eval(QUEUE_JS, timeout=180))
    dbg("queue", raw)
    if raw.startswith("ERR"):
        raise ShowError(raw.replace("ERR ", ""))
    info = json.loads(raw)

    pid = info.get("prompt_id")
    if not pid:
        for _ in range(25):
            q_now, h_now = _server_ids(addr)
            fresh_q = [x for x in q_now if x not in known]
            fresh_h = [x for x in h_now if x not in known]
            if fresh_q or fresh_h:
                pid = (fresh_q or fresh_h)[0]
                dbg("queue", f"差集认领 prompt_id={pid}（队列新 {len(fresh_q)} / 历史新 {len(fresh_h)}）")
                break
            time.sleep(0.4)

    if not pid:
        raise ShowError("前端已提交但认领不到 prompt_id")
    info["prompt_id"] = pid
    return info


def close() -> None:
    """**不要调用。** 这个窗口留给用户，生图生视频都要接着用。

    2026-12-03 起浏览器是独立进程（`attach --cdp` 连上去的），此时 `close` 会
    真的把整个浏览器关掉。所以这里只 detach 断连接，绝不动那个窗口。
    """
    code, _, _ = _run(["-s=" + SESSION, "detach"], timeout=30)
    if code == 0:
        return
    # 只有非 attach 的旧会话（不存在了）才会走到这里
    _run(["-s=" + SESSION, "close"], timeout=30)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="把工作流铺到 ComfyUI 画布上")
    ap.add_argument("--addr", default="http://127.0.0.1:8188")
    ap.add_argument("--file", required=True, help="workflows 目录下的文件名")
    ap.add_argument("--title")
    a = ap.parse_args()
    print(json.dumps(show(a.addr, a.file, a.title or a.file.replace(".json", "")),
                     ensure_ascii=False))
