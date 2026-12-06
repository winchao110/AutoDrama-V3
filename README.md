# AutoDrama V3（别名：自动短剧V3）

> 一句话 / 小说 / 剧本进去，**资产图和视频真跑出来**。
> 仓库：https://github.com/winchao110/AutoDrama-V3
> 配套节点包：**[ComfyUI-Drama3Panel](https://github.com/winchao110/ComfyUI-Drama3Panel)**

---

## 这是什么

AutoDrama V3 是一个 **Agent 技能**（WorkBuddy / Claude Skills 格式的 `SKILL.md` 包），不是 pip 包、也不是 ComfyUI 节点。
它负责「想 + 写 + 建 + 跑」这一整条流水线：

```
剧本 → 资产提示词 → 建资产工作流（画布）→ 跑资产图
                        ↓ 不停顿
      → 视频提示词 → 建视频工作流（画布）→ 跑视频
```

提示词体系完全沿用画布助手（CanvasAssistant）那套：`cinematic-director` 出剧本 → `08 资产提示词模板` → `minimax-h3-prompt` 五块式视频提示词。

**别名说明**：老名字叫「自动短剧V3」，两个名字指向同一个技能，触发词里都保留着。

---

## ⚠ 必须搭配 ComfyUI 节点包

**本技能不能单独使用。** 它所有画布操作、面板设定（画幅 / 像素 / 提示词语言 / 蓝图名 / 自动开关）、
资产图与视频的落盘、面板切项目，都依赖节点包：

**ComfyUI-Drama3Panel** — https://github.com/winchao110/ComfyUI-Drama3Panel

没装这个节点包会发生什么：脚本能写 board.json，但**建不了画布工作流、读不到面板设定、跑不出图**。

安装节点包（装到你的 ComfyUI）：

```bash
cd <ComfyUI>/custom_nodes
git clone https://github.com/winchao110/ComfyUI-Drama3Panel.git
# 重启 ComfyUI
```

---

## 环境要求

| 项 | 要求 |
|---|---|
| Python | 3.9+，只依赖标准库（无第三方包） |
| ComfyUI | 本地运行，默认 `http://127.0.0.1:8188` |
| 节点包 | ComfyUI-Drama3Panel（见上） |
| 子图蓝图 | 名字带「生图默认」和「视频默认」的蓝图；技能自带 3 份，**第一次运行自动装**进 `user/default/subgraphs/`（界面「子图蓝图 → 我的蓝图 → User」） |

---

## 安装

把整个 `AutoDrama V3` 文件夹放进技能目录：

```
~/.workbuddy/skills/AutoDrama V3/     # Windows: C:\Users\<你>\.workbuddy\skills\AutoDrama V3\
```

目录里必须有 `SKILL.md`（入口）。放好后技能列表里会出现 **AutoDrama V3**。

---

## 怎么用

直接说人话即可，例如：

- 「用 AutoDrama V3 把这段小说做成短剧」
- 「自动短剧V3，做一集《泡面查岗》」
- 「接着做瓦岗传奇第二部分」

技能开工前会先跑 `probe` 读你的面板设定（风格 / 画幅 / 像素 / 提示词语言 / 生成蓝图），
不会自己拍默认值。

### 全流程只有两处停顿

两处都由短剧面板「本剧设定 → 自动」的两个开关决定：

| 开关 | 不勾（默认） | 勾了 |
|---|---|---|
| 自动生成资产 | 建好资产工作流就停，一个任务不提交；你在画布上点运行也行，说「继续」它收图 | 把资产图全部跑完 |
| 自动生成视频 | 建好视频工作流就停，一个任务不提交 | 把视频全部跑完 |

**资产图跑完不再停下来问「这批行不行」**——直接接着写视频提示词、建视频工作流。

---

## 命令速查

```bash
$PY scripts/drama_v3.py probe                  # 探活 + 读面板设定 + 列蓝图（缺蓝图会自动装）
$PY scripts/drama_v3.py blueprints --install   # 手动补装自带 3 份蓝图（只补缺的）
$PY scripts/drama_v3.py assets  --board <项目>/剧本/Post1board.json   # 建资产工作流，按开关决定跑不跑
$PY scripts/drama_v3.py assets  --board <项目>/剧本/Post2board.json   # 第 2 部分（也可 --post 2）
$PY scripts/drama_v3.py assets  --board ... --run-only             # 收用户手动跑出来的图 + 只补缺的
$PY scripts/drama_v3.py videos  --board ...                        # 建视频工作流，按开关决定跑不跑
$PY scripts/drama_v3.py videos  --board ... --run-only             # 只补缺的段
$PY scripts/drama_v3.py show --file sun/<剧名>/<剧名>_Post1资产生成.json   # 把工作流铺到 ComfyUI 画布并居中（可带子目录）
$PY scripts/drama_v3.py migrate --all                              # 老项目整理成 Post1/Post2 结构（带备份）
$PY scripts/drama_v3.py wfmove                                     # 把 workflows 根上技能建的老工作流收进 sun/<剧名>/（--dry 先看）
```

常用开关：`--post N`（第几部分）、`--only 名字1,名字2`（只重跑这几个）、`--force`（全部重来，慎用）、
`--asset-blueprint` / `--video-blueprint`（临时换蓝图）、`--no-show`（不碰浏览器）、`--debug`（每步调试输出）。

---

## 目录结构

```
AutoDrama V3/
├── SKILL.md                     # 技能主文件（铁律 / 五步流程 / board.json 模板）
├── README.md                    # 本文件
├── assets/
│   ├── defaults.json            # 兜底默认（画幅 / 像素 / 语言 / 蓝图名 / 提示词前缀）
│   └── blueprints/              # 自带 3 份子图蓝图，第一次运行自动装进 ComfyUI
├── references/                  # 提示词规范：剧本引擎 / 资产提示词 / H3 五块式 / 运镜语料
└── scripts/
    ├── drama_v3.py              # CLI 主程序（probe / assets / videos / blueprints / show）
    ├── comfy_graph.py           # ComfyUI 图工具：蓝图发现 / 工作流构建 / 提交 / 收集
    └── show_canvas.py           # 把工作流铺到 ComfyUI 浏览器画布并居中（playwright-cli）
```

产物都落在 `<ComfyUI>/output/<剧名>/`，**按「部分」分文件**，做第 2 部分不会覆盖第 1 部分：

```
<剧名>/
├── 剧本/      Post1board.json  Post1剧本.txt  Post2board.json  Post2剧本.txt
├── 提示词/    Post1提示词.txt  Post2提示词.txt
├── 工作流/    Post1资产.json   Post1视频.json  Post2资产.json   Post2视频.json
├── 资产图/    全剧共用（同名图只出一张）
└── 视频/      全剧共用，文件名 PTxxExx 里带部分号
```

ComfyUI 那头的同一份工作流**按剧名分文件夹**放，一部剧一个夹，列表里不再几十个 json 混在一起：

```
<ComfyUI>/user/default/workflows/sun/<剧名>/
├── <剧名>_Post1资产生成.json
├── <剧名>_Post1视频生成.json
└── <剧名>_Post2资产生成.json …
```

`--run-only` 读回时按「`sun/<剧名>/` → `workflows` 根（老位置）→ 项目 `工作流/`」三级找，老工作流也能接着跑。
以前散在 workflows 根上的老文件，跑一次 `python scripts/drama_v3.py wfmove` 就会收进 `sun/<剧名>/`（只搬 `output` 下真有同名项目夹的，不碰你手存的工作流）。

老布局（根下 `board.json` / `剧本.txt` / `提示词.txt`）跑一次 `assets` 或 `migrate --all` 会自动整理成上面这套，旧文件备份在项目里的 `_旧布局备份_*`。

---

## 和画布助手的分工

| | 画布助手（CanvasAssistant） | AutoDrama V3（本技能） |
|---|---|---|
| 提示词规范 | 自己的三阶段 | 完全搬照同一套（references 就是同一批文件） |
| 画布 | DramaCanvas 卡片 | ComfyUI 原生画布：子图蓝图实例 + SaveImage / SaveVideo |
| 跑不跑 | 只搭不跑 | 看面板「自动」开关，两处闸门 |

---

## 常见问题

| 现象 | 处理 |
|---|---|
| `没找到名字带「生图默认」的蓝图` | 正常会自动补装；还报错就手动 `blueprints --install`，再确认 ComfyUI 的 userdata 可写 |
| 画布没自动显示 | 缺 `playwright-cli` 或浏览器；工作流已写进 `workflows/sun/<剧名>/`，用 `show --file sun/<剧名>/<剧名>_PostN资产生成.json` 重试或在 ComfyUI 左侧打开 |
| 视频比设定长一点 | H3 的 `length` 必须满足 `≡ 5 mod 17`，实际时长会比 `sec` 多 0.08–0.67 秒，属正常 |
| 面板没切到当前项目 | 面板只在建图时切「当前项目」，**不弹窗**；自己点顶部「短剧」按钮打开 |

---

## License

MIT
