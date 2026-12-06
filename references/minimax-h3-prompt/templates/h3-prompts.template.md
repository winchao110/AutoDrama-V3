# 《剧名》H3 分段提示词

> 本文件由「MiniMax H3 提示词生成」技能产出：剧本进去，五块式 H3 提示词出来。
> 每段只有五块：`subject_definitions:` → `retention_analysis:` → `detailed_description:` → `overall_soundscape:` → `non_diegetic_music:`。
> 身份 / 音色 / 本段开场都写在 `subject_definitions:`；`retention_analysis:` 只留全局声明一句。
> 不写 `summary:`，也不写 `fully_preserved` / `continuity_in`。
> 拆段拆镜有最小粒度：短台词、微表情、眼神、喉结、单字语气词、小动作一律并进相邻段、写进同一镜的动作流，不许单独成镜成段。
> **每镜的景别必须点名主体，写法固定 `S编号+名字`**：`[Shot 1] S1沈砚 正面近景，胸口以上入镜…`，不许只写「胸口以上入镜」；
> **禁代词**（他 / 她 / 对方 / 对面人物 / 这人 / 那人），一个人提几次写几次 `S2老何`。
> **台词与 `says:` 同一行**：`S1沈砚 says:<d>[Chinese]台词</d>`，不许换行另起一段；**`[Shot N]` 之间空一行**。
> **风格句按用户填的写**：用户给了画风（如「国漫 3D 动画三渲二风格，虚幻 5 引擎质感」）就**原样**放进
> `retention_analysis:` 首句、一字不改；**用户没填才用下面这句写实默认「真人实拍电影质感」**，
> 不许自己改成二次元 / 国漫 / 三渲二。一部剧所有段复用同一句，不逐段换画风。
> **台词按语速排**：正常叙事 3～4 字/秒（按 3.5 算）、吵架急促 4.5～5 字/秒；**一段装得下就不拆两段**，
> **一段最多 4 个 `[Shot N]`**（2–4 镜常态）；同一人连说 30 字以内挤进同一镜，中间不插他人动作。段数要少、镜头也不能多。
> **无台词的镜句末必挂静音闸**：`【Important: NO dialogue in this shot, mouth closed, no lip movement, do NOT repeat previous line】`
> （原样照抄，中英两版都挂；有台词的镜不加）。
> **无台词的纯动作镜先并镜**：相邻上 / 下有**这个主体人物自己**台词的，动作并进那镜（并入后那镜不挂静音闸、后面 `[Shot N]` 重编号）；
> 没有的（相邻只有别人台词也算没有）才留独立镜、明写「闭着嘴 / 没有说话」再挂静音闸——防止 H3 在只有动作的镜里乱说别人的台词。

---

## P01 · 段标题（一句话说清这段发生了什么）

id: P01 | sec: 12 | chapter: 第一章 | logline: 沈砚签下命令要连夜送走人，老何拿他娘顶回去，沈砚一句顶死。
camera: "" （写不出戏因就不用运镜；要用则写 move id + why + lead）
refs: c1, c2, s1（<Picture 1>=人物甲 / <Picture 2>=人物乙 / <Picture 3>=场景；人物→场景→道具）

### 中文（送生成）

```text
subject_definitions:
<Subject 1>：沈砚，外貌衣着形象严格参考图<Picture 1>的人物。S1是说话人，他在整部剧里只使用一种固定音色：三十岁左右男声，中低音，音色偏冷、气息稳，语速偏慢，句尾往下压；全剧固定，禁止忽高忽低。
<Subject 2>：老何，外貌衣着形象严格参考图<Picture 2>的人物。S2不是说话人，无台词。
<Subject 3>：审讯室，<Picture 3>，水泥墙、铁桌居中、门在画面右侧，桌上一盏罩灯。本段开场：沈砚坐在铁桌远端、面朝画面右侧，右手握着笔；老何站在门边、身体侧向沈砚，手里攥着帽子，虚在画面左前景。

retention_analysis:
真人实拍电影质感，24fps，竖屏 9:16 画幅，自然皮肤质感，冷灰绿灯光，背景自然退开；全程无屏幕文字、无字幕、无水印、无台标、无 UI；无配乐，只有环境声与人声；对白只走声音，画面里不许烧任何字幕或文字。

detailed_description:
[Shot 1] S1沈砚 过肩近景，胸口以上入镜，机位固定；前景是 S2老何的肩膀虚在画面左侧，焦点落在 S1沈砚签字的手上，笔从纸的左上角划到签名处。S1沈砚抬眼看向画面左侧。S1沈砚 says:<d>[Chinese]签了，今晚就送走，别留在城里过夜。</d>

[Shot 2] 反打 S2老何 近景，腰部以上入镜，焦点落在 S2老何身上，S1沈砚虚在画面右侧前景。S2老何往前迈半步，帽子被攥出褶，下巴抬起来。S2老何 says:<d>[Chinese]过夜？他家里还有个老娘。</d>

[Shot 3] S1沈砚 过肩近景，胸口以上入镜，笔尖在纸上顿住；S1沈砚抬起眼，视线越过镜头钉在画面左侧。S1沈砚 says:<d>[Chinese]那就让他娘来收。</d>

[Shot 4] 反打 S2老何 近景，胸口以上入镜，机位固定；S2老何嘴唇闭着，没有说话，攥帽子的手垂到身侧，眼睛没离开画面右侧。【Important: NO dialogue in this shot, mouth closed, no lip movement, do NOT repeat previous line】

overall_soundscape:
室内低底噪，窗外雨声，椅子腿刮地。

non_diegetic_music:
N/A
```

### 英文（可选镜像，同结构、同镜数）

```text
subject_definitions:
<Subject 1>: SHEN YAN, appearance and wardrobe strictly referencing <Picture 1>. S1 is the speaker; one fixed voice for the whole drama: a man around thirty, mid-low register, cool and steady tone, slow pacing, sentence endings pressed down; fixed, never wavering.
<Subject 2>: LAO HE, appearance and wardrobe strictly referencing <Picture 2>. S2 is not a speaker, no dialogue.
<Subject 3>: the interrogation room, <Picture 3>, concrete walls, iron table centred, door at frame right, a shaded lamp on the table. Opening: SHEN YAN sits at the far side facing frame right, right hand on the pencil; LAO HE stands by the door, body turned toward him, clutching his cap, soft in the left foreground.

retention_analysis:
Realistic cinematic style, 24fps, vertical 9:16 framing, natural unretouched skin texture, cold grey-green lamplight, background falling away naturally; no on-screen text, subtitles, watermark, logo or UI at any moment; no score, only ambience and voices; the spoken dialogue stays audio only, with no subtitles or captions of any kind burnt into any frame.

detailed_description:
[Shot 1] S1 SHEN YAN, over-the-shoulder close-up, chest up in frame, camera fixed; foreground S2 LAO HE's shoulder soft at frame left, focus on S1 SHEN YAN's hand signing the paper, the pen travelling from the upper left corner to the signature line. S1 SHEN YAN lifts his eyes toward frame left. S1 SHEN YAN says:<d>[Chinese]签了，今晚就送走，别留在城里过夜。</d>

[Shot 2] reverse close-up, S2 LAO HE waist up in frame, focus on S2 LAO HE, S1 SHEN YAN soft in the right foreground. S2 LAO HE steps half a pace forward, his cap crushed in his grip, chin lifting. S2 LAO HE says:<d>[Chinese]过夜？他家里还有个老娘。</d>

[Shot 3] S1 SHEN YAN, over-the-shoulder close-up, chest up in frame, the pen tip halting on the paper; S1 SHEN YAN raises his eyes and pins them past the lens toward frame left. S1 SHEN YAN says:<d>[Chinese]那就让他娘来收。</d>

[Shot 4] reverse close-up, S2 LAO HE chest up in frame, camera fixed; S2 LAO HE keeps his lips closed without speaking, the hand gripping the cap dropping to his side, his eyes never leaving frame right. 【Important: NO dialogue in this shot, mouth closed, no lip movement, do NOT repeat previous line】

overall_soundscape:
Low room tone, rain against the window, a chair leg scraping the floor.

non_diegetic_music:
N/A
```

---

## P02 · 下一段标题

（同上五块结构。非首段的「本段开场」要把上段尾镜的位置 / 朝向 / 手里东西写成事实，不许用「仍然 / 如前」继承；上段尾镜与本段首镜不得同景别同方向。）

---

## 自检

- 只有五块、顺序正确：是 / 否
- 没有 `summary` / `fully_preserved` / `continuity_in`：是 / 否
- `subject_definitions` 按 人物→场景→道具，每人一条、每场景一条、每道具一条：是 / 否
- 说话人条带固定音色行，不开口的人写「不是说话人，无台词」：是 / 否
- 场景条带「本段开场」站位（无场景图时并进第一个人物条末尾）：是 / 否
- `retention_analysis` 只有全局声明一句、没重复身份 / 站位 / 音色：是 / 否
- `detailed_description` 第一个字就是 `[Shot`：是 / 否
- 台词全部在 `<d>[Chinese]…</d>`、说话人写 `S1沈砚 says:` 且**与台词同一行**：是 / 否
- **`[Shot N]` 之间空一行**、`detailed_description` 后不空行：是 / 否
- 人物一律 `S编号+名字`、没有「他 / 对方」指人：是 / 否
- Shot 内无时长、无光影：是 / 否
- **每个 Shot 的景别 / 入镜范围都点了名**（`S1沈砚` 这种编号+名字），没有「胸口以上入镜」这种无主语句：是 / 否
- **风格句照用户填的写**（没填就是「真人实拍电影质感」写实默认，没自作主张改二次元 / 国漫）：是 / 否
- 每段开场站位重写、无跨段指代：是 / 否
- 没有「一句话 / 一个微动作」单独成段：是 / 否
- **一段装得下的没拆成两段**（同一场戏尽量一段写完；**一段 ≤4 个 `[Shot N]`**，同一人连说 ≤30 字挤在同一镜、中间不插人）：是 / 否
- **无台词的镜句末都挂了静音闸**（`【Important: NO dialogue in this shot, mouth closed, no lip movement, do NOT repeat previous line】`），有台词的镜没挂：是 / 否
- **无台词纯动作镜已先并镜**：相邻上 / 下有本镜主体人物自己台词的已把动作并进去、原镜删除、后面 `[Shot N]` 重编号、并入后不挂静音闸；没有同人台词的已明写「闭着嘴 / 没有说话」再挂静音闸：是 / 否
- **台词按语速核过**（正常 3～4 字/秒按 3.5 算、吵架 4.5～5；18 秒段 ≤66 / 吵架 ≤90 字）：是 / 否
- 微表情 / 眼神 / 喉结 / 单字语气词没被拆成独立 [Shot]，都并在同一镜里：是 / 否
- 画幅与画布设置一致（设置 9:16 就写竖屏）：是 / 否
- 带人镜头未超中近景：是 / 否
- 运镜 id 合法、有 why、一段最多一个：是 / 否
- 无字幕声明已带、有台词段补 audio-only 句：是 / 否
- 本段开口人物每人一条音色：是 / 否
- 硬问题：0 / 建议：N

> 任一项标「否」= 硬问题，回去改提示词再来。硬问题为 0 才能交付。
