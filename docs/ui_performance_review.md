# 星迹 StarTrail · UI 延迟 / 性能与交互体验审查报告

> 审查人：高见远（架构师）｜范围：`app/` 下全部 37 个 `.py` ｜环境：Windows + PySide6 6.11.1（无头 offscreen 验证）
> 审查性质：**只读**，未修改任何源码。结论基于代码走查 + 无头实例化/插桩验证。

> ⚠️ **适用版本说明**：本审查基于 **v1.1.0**（撰写时 `app/` 共 37 个 `.py`）。截至 **v1.2.0**，`app/` 已增至 40 个 `.py`，部分问题已被修复或受后续重构影响：
> - **F1（主线程 TLE 网络阻塞）、F5（LoadingOverlay 忙等重绘）经复核已在 v1.2.0 修复**，详见各条目标注与第 5 节。
> - **F2–F4、F6–F12 未经 v1.2.0 逐条复核**，文中行号可能已偏移，引用前请以当前代码为准。
> 本文件作为历史技术债快照保留，请勿据此"修复一个已修复的问题"。

## 0. 方法与环境结论

- 通读 `app/` 全部 37 个文件，重点审查 `main_window.py`、`views/*`、`widgets/star_chart.py`、`gl_hybrid_chart.py`、`gl_star_chart.py`、`widgets/seeing_chart.py` 及 `api/astronomy_api.py`、`api/client.py`、`core/background_worker.py`。
- 用 `QT_QPA_PLATFORM=offscreen` 实例化 `MainWindow` 并切换 4 个视图 → 构建/切换**无运行时报错**（首屏默认渲染器为 **GLHybridChart**，因 `config.pro_settings["gl_renderer"]` 默认为 `True`）。
- 插桩验证：`StarChart._refresh_network()` 在 **MainThread** 上同步调用了 TLE 网络获取函数（`_fetch_tle`），**确认主线程网络阻塞**。
- 关键事实：`sky = SkyCalculator()` 在模块导入时仅为实例化，`_ensure_loaded()`（加载 16MB `de421.bsp`）是**懒加载**，首次 compute 走后台线程，故**启动主线程不阻塞于星表**。

## 1. 确认问题（Findings）

> 严重度：高 / 中 / 低。路径标注：`[默认GL]` = GLHybridChart（默认渲染器）；`[StarChart回退]` = `gl_renderer=False` 时；`[全局]` = 所有路径。

---

### F1 ｜ `app/widgets/star_chart.py:224` ｜ 主线程阻塞（网络） ｜ **高** ｜ [确认] ｜ **[v1.2.0 已修复]**

- **问题描述**：`_refresh_network()`（由 `QTimer.singleShot(3000, …)` 与 `_network_timer` 600000 触发，仅专业模式）在 GUI 线程**同步**调用 `bg_data = sky.get_satellite_positions_bg(dt)`；而 `get_satellite_positions_bg`（`astronomy_api.py:961`）内部直接调用 `self._fetch_tle()` → `get_session().get(url, timeout=10)`（`astronomy_api.py:803`）——这是一个**阻塞式网络请求**。卫星位置的后台计算（`compute_satellites_bg`）虽在后台，但**取 TLE 这一步却发生在主线程**。
- **影响**：在 TLE 缓存缺失 / 首次运行 / 每小时过期时（本地 `~/.startrail/tle_cache.json` 不存在），UI 线程会被 Celestrak 请求**同步冻结，最坏约 10 秒**（超时 10s），表现为界面假死、动画/鼠标无响应。这是全应用最严重、也最易被复现的卡顿点。
- **优化建议**：把 `_fetch_tle`（即 `get_satellite_positions_bg`）整体移入后台，照抄 `GLHybridChart._refresh_net`（`gl_hybrid_chart.py:121-131`）的写法——`_refresh_network` 中改为 `run_in_background(lambda: (sky.get_satellite_positions_bg(dt), self._fetch_aircraft_bg(dt)), on_finished=...)`，在主线程只做 `compute_satellites_bg` 的结果赋值与 `update()`。即「取数+计算都在后台，主线程只收结果」。

---

### F2 ｜ `app/widgets/star_chart.py:337-371`（及 `gl_hybrid_chart.py:404-412`）｜ 重绘风暴 ｜ **高** ｜ [确认]

- **问题描述**：`StarChart` 设 `setMouseTracking(True)`（`:82`），其 `mouseMoveEvent` 在每次鼠标移动时调用 `self.update()`（平移分支 `:360`、悬停命中变化分支 `:370`）；同模式的 `GLHybridChart`（`gl_hybrid_chart.py:404-412`）也在每次移动时 `self.update()`。每次 `update()` 触发**整图重绘**：`paintEvent`（`:486-570`）要重画背景渐变、约 60 颗恒星（每颗含多重径向渐变光晕 + 内高光）、星座线、太阳日冕（4 层渐变）、月球、卫星轨迹、航空器、最多 18 个 DSO 标签、悬停环、信息面板等。鼠标移动约 60–125Hz，即每秒最多 60–125 次全量重绘。
- **影响**：拖动/悬停星图时主线程被重绘占满，有效帧率骤降、交互发涩；`_tick` 中已有「`_last_paint_ms>40` 跳帧」逻辑（`:264-267`），侧面印证绘制本身偏重。
- **优化建议（收益最大的一招）**：(1) 将**静态星场缓存为 `QPixmap`/`QImage`**——只在数据刷新（`_on_done`）、缩放/平移（view 变换）改变时重绘位图，鼠标移动时仅叠加「悬停环 / 十字线 / 信息面板」这一层廉价覆盖；这是 StarChart 路徑性能提升的关键。(2) 对悬停重绘用 ~16–30ms 的 `QTimer` **合并（coalesce）** 多次 `update()`，避免每 move 一次。(3) GL 路径同理：把随动覆盖层与 GL 场景分离，平移/缩放用脏标记而非每 move 全帧重绘。

---

### F3 ｜ `app/widgets/star_chart.py:666-688` ｜ 重绘风暴（冗余计算） ｜ **中** ｜ [确认][StarChart回退]

- **问题描述**：`_draw_constellation_lines` 每次重绘都先构建 `star_pos` 字典（较好），但随后对**每条**星座连线都遍历**全部 `_stars`** 两次按 ra/dec 就近匹配（`:682-687`），复杂度 O(连线数 × 星数)。该函数在每次 `paintEvent` 调用，与 F2 的「每鼠标移动全量重绘」叠加放大。
- **优化建议**：在 `_refresh_async` 的 `_on_done` 或视图/数据变更时，预构建 `name → (sx, sy)` 映射（一次），星座线直接引用；或预先把连线端点算好缓存，paint 时只读。

---

### F4 ｜ `app/widgets/star_chart.py:1109-1116` ｜ 重绘风暴（冗余计算） ｜ **中** ｜ [确认][StarChart回退]

- **问题描述**：`_draw_aircraft_warnings` 在**每次 paint**（且选中某对象时）都调用 `check_aircraft_proximity(self._aircraft, …)` 实时计算邻近告警。结合 F2，鼠标移动即每帧重算。
- **优化建议**：邻近计算结果应在 `_on_aircraft_done` / **选中对象变化**时算一次并存入 `self._aircraft_warnings`（该成员已存在却被每帧覆盖），paint 内只读缓存。

---

### F5 ｜ `app/widgets/loading_overlay.py:20-22,36` ｜ QTimer 误用（忙等重绘） ｜ **中** ｜ [确认][全局] ｜ **[v1.2.0 已修复]**

- **问题描述**：`LoadingOverlay._timer = QTimer()` 后直接 `self._timer.start()`，**未设置 interval**。QTimer 默认 interval 为 0 → 在每个事件循环周期都触发 → loading 转圈在可见期间以**最高频率（接近忙等）不停重绘**，既浪费 CPU，又让旋转动画抖动/速过快。
- **优化建议**：启动前 `self._timer.setInterval(40)`（约 25fps）或 `self._timer.start(40)`。

---

### F6 ｜ `app/widgets/gl_hybrid_chart.py:328-357` ｜ 重绘风暴（冗余计算） ｜ **中** ｜ [确认][默认GL]

- **问题描述**：`_ov_dso` 对**每个 DSO 对象**都在循环内调用 `self._approx_lst()`（`:334`），其内部做 `SkyCalculator._julian_day(dt)` + `datetime.now()` + 模块 import，且**每帧（每次 paintGL / 每次鼠标移动 / 动画 33ms tick）重复**。同时每个 DSO 的高度/方位三角函数也每帧重算；而对照 `StarChart` 是在后台预计算 DSO 可见性。
- **优化建议**：LST 在循环前算一次；DSO 的屏幕坐标/高度在**数据或视图变换变更时**预计算并缓存，paint 的覆盖层只读取，不在每帧重算。

---

### F7 ｜ `app/views/forecast_view.py:424,607` 与 `app/views/calendar_view.py:196-197,507,525,665` ｜ 主线程阻塞（计算） ｜ **中** ｜ [确认][全局]

- **问题描述**：多处 Skyfield 同步计算发生在 GUI 线程：
  - `forecast_view._refresh_data`（由 `on_show` 经 `QTimer.singleShot(0,…)` 调用）在 `:424` 同步 `sky.get_moon_phase()`；`_update_pro_data`（`:607`，由 `on_mode_changed` 调用）同步 `sky.get_moon_phase()`。
  - `calendar_view` 在视图构建 / `on_show`（`:196-197, :507, :525, :665`）同步调用 `sky.get_moon_phase()`、`sky.get_planet_positions()`（`:507`）。
  - 这些方法均会 `_ensure_loaded()`；若后台 BSP 尚未加载完，**首次切换到 forecast/calendar 会在主线程同步加载 16MB `de421.bsp`**，造成明显卡顿/短暂冻结。
  - 注：`calendar_view:553` 的 `sky.get_satellite_positions()`（含网络）已正确包在 `run_in_background`（`:592`），不是问题；`forecast_view._update_astronomy`（`:557-599`）也正确用了后台，但 `_refresh_data` 的 `:424` 又同步调了一次，属不一致。
- **影响**：切换到「观星预报 / 天文日历」时主线程被 Skyfield 计算占用（数十 ms，最坏含 BSP 主线程加载数百 ms），交互有可感知顿挫。无头验证中切换这两个视图即在主线程执行了上述计算（未崩溃，但确为同步）。
- **优化建议**：将 `get_moon_phase` / `get_planet_positions` / `get_all_events` 等经 `run_in_background` 执行（先显示「计算中…」占位），复用 `forecast_view._update_astronomy` 已有的后台写法；并在 `MainWindow` 启动 loading 期间**预热 BSP**（`run_in_background(lambda: sky.get_bright_stars_altaz(datetime.now(), 5.5))`），使首次视图切换不再触发主线程加载。

---

### F8 ｜ `app/widgets/gl_star_chart.py:87-89`（及 `gl_hybrid_chart.py:69`）｜ QTimer 误用 ｜ **低/中** ｜ [确认]

- **问题描述**：`GLStarChart._tick_timer.start(33)` **无任何空闲门控**，每 33ms 无条件 `self.update()` → 常驻 30fps GL 重绘。而 `GLHybridChart` 的 `_tick`（`:69`）虽同为 33ms 常驻，但有 `_idle` 门控（空闲时不重绘，仅做空回调，浪费较小）。
- **影响**：`GLStarChart` 当前为**死代码**（从未被实例化；默认用 GLHybrid，关闭 GL 用 StarChart），但一旦启用即为常驻 CPU/电量消耗。
- **优化建议**：GLHybrid 的 `_tick` 空闲时直接 `stop()` 而非空转；删除或修正 `GLStarChart` 的常驻 timer（采用「脏标记/交互时才重绘」），并考虑整体移除未接线的 `GLStarChart` 以降维护风险。

---

### F9 ｜ `app/widgets/star_chart.py:538-539,1523-1549` ｜ 重绘风暴（轻微） ｜ **低** ｜ [确认][StarChart回退]

- **问题描述**：`paintEvent` 每帧调用 `sky.get_jd()`/`sky.get_mjd()`（虽为廉价 `@staticmethod`），且专业模式下 `_draw_cursor_cross` 每帧再算 `sky.get_jd()` + `sky.airmass()`。属纯数学，开销很小，但属「每帧无谓重算」。
- **优化建议**：JD/MJD 可按秒缓存；cursor cross 的坐标换算保留，但避免每帧重复取 JD。

---

### F10 ｜ `app/main_window.py:342-347` ｜ 布局抖动（轻微） ｜ **低** ｜ [确认][全局]

- **问题描述**：侧边栏拖拽 `_on_resize_drag` 在每次鼠标移动时 `self.sidebar.setFixedWidth(new_w)` 并**同步写 `config.pro_settings["sidebar_width"] = new_w`**。`setFixedWidth` 触发顶层 HBoxLayout 每 move 重排（较轻），且每 move 改配置字典（持久化本就在 `release` 时做一次）。
- **优化建议**：拖动期间只 `setFixedWidth` 不写配置；配置写入保留在 `_on_resize_release` 即可（已做）。优先级低。

---

### F11 ｜ 视觉 / 一致性 ｜ **低（建议级，非缺陷）** ｜ [观察]

- 设计系统整体统一：`Theme` 提供圆角(8/14/20)、玻璃态、配色、字体工厂，`glass_card`/`collapsible_card`/`ui_kit`/`guide_card` 复用良好。
- 不一致点（供打磨，不影响性能）：
  - 星图/GL 的手绘覆盖层（信息面板固定 10px、zoom 指示器 8px、`SidebarResizer` 拖拽手柄）与 `Theme.CORNER_RADIUS_*`(14) 未完全对齐；建议覆盖层圆角也走 `Theme`。
  - 字体：QLabel/按钮统一用 `Theme.font(...)`；但 `gauge.py` 直接 `QFont(Theme.FONT_FAMILY, 28, Bold)`（`:93`、`:101`）绕过了字体工厂，建议统一。
  - 高分屏：`main.py:12-14` 设 `PassThrough` + Qt6 默认 `AA_EnableHighDpiScaling` → 高分屏清晰；但 `PassThrough` 在 150% 等非整数缩放下可能略糊（属预期取舍）。
  - 空/加载/错误态：各视图有 LoadingOverlay 与占位文字（如「正在获取卫星…」），但星图在卫星/航空器**获取失败时**多为静默（仅 `ac_label` 文案），缺少统一错误态/轻提示。

---

### F12 ｜ 启动性能 ｜ **低（已确认无阻塞，给建议）** ｜ [观察]

- **已确认无阻塞**：BSP 懒加载 + 首次 compute 走后台；SkyView 在 `_create_content` 急切创建但仅触发后台任务与定时器，**启动主线程不卡于星表**。
- **建议**：因 F7 风险，建议在 `MainWindow.__init__` 显示 loading 期间**主动预热 BSP**（一次后台 compute 即可触发 `_ensure_loaded`），消除「首切到 forecast/calendar 前后台未加载完 → 主线程加载 16MB」的隐患。

---

## 2. 按严重度 / 类型汇总

| 编号 | 类型 | 严重度 | 路径 | 一句话 |
|------|------|--------|------|--------|
| F1 | 主线程阻塞（网络） | **高** | StarChart回退（专业模式） | `_refresh_network` 在主线程同步下载 TLE，最坏冻结 ~10s **（v1.2.0 已修复：已改为 `run_in_background`）** |
| F2 | 重绘风暴 | **高** | 全局（鼠标移动） | 星图每鼠标移动整图重绘（含多重渐变星体） |
| F3 | 重绘风暴（冗余计算） | 中 | StarChart回退 | 星座线每帧 O(连线×星) 重复匹配 |
| F4 | 重绘风暴（冗余计算） | 中 | StarChart回退 | 航空器邻近告警每帧重算 |
| F5 | QTimer 误用（忙等） | 中 | 全局 | LoadingOverlay timer 未设 interval（0ms 忙等重绘） **（v1.2.0 已修复：`start(40)`）** |
| F6 | 重绘风暴（冗余计算） | 中 | 默认GL | GLHybrid 每帧重算 DSO 高度/方位 + 循环内 `_approx_lst` |
| F7 | 主线程阻塞（计算） | 中 | 全局 | forecast/calendar 切换时同步 Skyfield 计算（含潜在主线程 BSP 加载） |
| F8 | QTimer 误用 | 低/中 | 默认GL（GLStarChart 死代码） | GLStarChart 33ms 常驻无门控重绘 |
| F9 | 重绘风暴（轻微） | 低 | StarChart回退 | 每帧取 JD/MJD、airmass |
| F10 | 布局抖动（轻微） | 低 | 全局 | 侧边栏拖拽每 move 写配置 + setFixedWidth |
| F11 | 一致性 | 低 | 全局 | 覆盖层圆角/字体/错误态未完全统一 |
| F12 | 启动 | 低 | 全局 | 无阻塞；建议预热 BSP |

**类型分布**：主线程阻塞 2（F1 网络 / F7 计算）｜重绘风暴 6（F2–F4、F6、F9、F2' in GL）｜QTimer 误用 2（F5、F8）｜一致性/启动 2（F11、F12）。

---

## 3. 体验优化 Top 5（按性价比排序）

1. **F1 · 修主线程 TLE 网络阻塞**（最高性价比）
   影响最大（可达 10s 冻结）、修法最省：把 `get_satellite_positions_bg`（含 `_fetch_tle`）整体移入 `run_in_background`，照抄 `GLHybridChart._refresh_net` 的写法。一行思路的重构即可消除最严重卡顿。

2. **F2 · 星图静态层位图缓存**（交互流畅度核心）
   将静态星场（背景星、亮星、星座线、日月、DSO 标签）渲染进 `QPixmap`/`QImage`，仅数据/视图变换变更时重绘；鼠标移动只叠加悬停环/十字线/信息面板。这是把「每鼠标移动全量重绘」降为「轻量覆盖」的最大单项收益，GL 与 StarChart 两路都适用。

3. **F7 · 视图切换 Skyfield 计算移后台 + 启动预热 BSP**
   把 forecast/calendar 的 `get_moon_phase`/`get_planet_positions` 等经 `run_in_background`；并在启动 loading 期间预热 BSP。消除「切换视图顿挫」与「首切触发主线程加载 16MB」的隐患。

4. **F5 · LoadingOverlay 定时器加 interval**
   一行修复（`setInterval(40)` / `start(40)`），消除 loading 期间的忙等重绘与 CPU 浪费。

5. **F3+F4+F6 · 把 paint 内的每帧重算移出**
   星座线 O(N×M) 匹配、航空器邻近告警、GL 路径 DSO 高度/方位 + 循环内 `_approx_lst`，统一改为「数据/视图变更时算一次并缓存，paint 只读」。一次系统性清理，覆盖多处冗余计算。

---

## 4. 疑似 / 需运行时进一步确认项

- **F1 的真实冻结时长**：插桩已确认 `_fetch_tle` 在 MainThread 调用；真实网络下的冻结秒数取决于 Celestrak 可达性与超时，建议在有网环境实测首跑 + 每小时过期的实际卡顿时长以量化。
- **F2/F6 实际帧耗时**：建议用 `QElapsedTimer` 在 `paintEvent`/`paintGL` 入口-出口打点，统计「静止 vs 鼠标移动」下的单帧 ms 与有效 FPS，量化重绘风暴（当前 `_last_paint_ms` 仅 StarChart 自测）。
- **F7 BSP 主线程加载触发概率**：取决于后台 BSP 加载与用户首次切换视图的时间差；可在 `_ensure_loaded` 入口加计时日志确认是否真在主线程发生。
- **GLHybrid 空闲 timer 空转**：`QTimer` 33ms 常驻但空闲不重绘，CPU 占用建议实测（通常不显著）。

---

## 5. 备注

- **v1.2.0 状态更新**：F1（主线程 TLE 网络阻塞）已在 `StarChart._refresh_network` 中改用 `run_in_background` 修复；F5（LoadingOverlay 忙等）已将定时器改为 `start(40)` 修复。F2–F4、F6–F12 未经本次复核，行号可能已偏移，引用前请核对当前代码。
- **默认渲染器是 GLHybridChart**（`gl_renderer=True`）。因此 F2/F6/F8 是**默认路径**的日常体验项；F1/F3/F4/F9 仅在用户关闭 GL 渲染器（`gl_renderer=False`，回退到 QWidget `StarChart`）时触发——但 F1 在该路径下严重度最高，仍应优先修。
- 全局已正确使用的后台化样例（可作为修复范本）：`forecast_view._update_astronomy`、`calendar_view:592`（`get_satellite_positions` 网络已在后台）、`GLHybridChart._refresh_net`、`StarChart._refresh_async`、`sky_view` 的各类 `run_in_background` 抓取。说明项目已有成熟的 `background_worker` 机制，F1/F7 仅需「把同步调用挪进已有机制」。
