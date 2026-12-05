# PackSwitch

Minecraft 跨版本资源包（材质包）双向无损转换工具，完整支持 **Java 版 1.7.2 – 26.4** 之间的正向升级与反向降级，兼顾原版核心机制、高清 PvP 材质包与 OptiFine / MCPatcher 扩展特性。

---

## 核心特性 (Features)

### 1. 全版本跨度双向转换引擎 (`1.7.2 – 26.4`)
* **双向无损升降级**：完整覆盖 1.13 扁平化重命名、1.14 / 1.19.4 / 1.20.2 / 1.21.4+ / 26.x 目录结构迁移、物品模型谓词（`overrides` / `items/`）映射及 `pack.mcmeta` 格式自动适配。
* **智能图集切片与回拼**：自动处理 `widgets.png`、`icons.png`、`bars.png`、附魔光效及新版 `gui/sprites/` 目录的拆分与逆向回拼，并严格区分 Windows NTFS 大小写路径重命名，确保严格模式下路径零告警。
* **转换后自检校验**：内置全流程完整性校验，转换结束自动输出格式与缺失项诊断结果，支持一键安装至本地 `.minecraft/resourcepacks` 目录。

### 2. 1.8 ↔ 1.9+ 红石粉贴图双向重构
* **兼容任意高清分辨率与垂直动画帧**：
  * **正向升级 (`≤1.8.9 → ≥1.9`)**：自动将横向 `redstone_dust_line.png` 顺时针旋转 90° 生成纵向 `line0` / `line1`，从 `redstone_dust_cross.png` 中心区域精准裁剪出 `redstone_dust_dot.png`，并保留转换 `redstone_dust_overlay.png`（全透明亦强制输出，彻底防止 1.21 原版白色高光叠加渗出）。
  * **反向降级 (`≥1.9 → ≤1.8.9`)**：逆向旋转 `line0` 并与 `dot` 合成旧版十字 `redstone_dust_cross.png` 与横向 `redstone_dust_line.png`。

### 3. 旧版动态 HUD 转 1.20.2+ 原版帧动画（零模组依赖）
* **像素级帧合成**：自动解析 `optifine/anim` 与 `mcpatcher/anim` 下指向已拆分图集（快捷栏、血条/准星、按钮、经验条等）的 `.properties` 动画配置，按 `glTexSubImage2D` 语义逐帧合成至 `gui/sprites/*.png` 竖直长条中，自适应 1× / 2× / 4× 高清倍率。
* **原生 `.png.mcmeta` 生成与九宫格保留**：为非正方形精灵（如动态快捷栏、动态按钮）显式写入像素级 `width` / `height` 帧信息，同时完整保留按钮原有的 `nine_slice` 九宫格缩放配置。转换后在 **1.20.2 – 26.4 原版客户端无需安装 OptiFine 或 Animatica 即可直接播放动态 HUD**。

### 4. OptiFine / MCPatcher 天空与动画配置路径自动修复
* **配置引用同步重写**：升级至 1.13+ 时，同步规范化改写 `optifine/` 下所有 `.properties` 文件内的 `source=`、`from=`、`to=`、`texture=` 等路径引用（包含 `mcpatcher/` → `optifine/` 迁移、小写化去空格、1.13 扁平化映射），彻底解决文件重命名导致的配置断链。
* **自定义天空专向加固**：自动将直接置于 `optifine/sky/` 根目录的老旧 `sky*.properties` 归位至 `optifine/sky/world0/`，自动补全省略的同目录同名 `source=` 贴图路径，并规范化 `blend=` 枚举值。

### 5. 高鲁棒性导入与跨平台体验
* **智能导入与容错**：支持 `.zip` 压缩包与本地文件夹拖拽/弹窗导入，支持批量队列转换；过滤 macOS `._*` 隐藏元数据文件，兼容非标准 `pack_format` 版本号。
* **文件夹误选与权限自动兜底**：若在 Windows 文件夹选择器中误选了材质包内部的 `assets/` 子目录，自动向上溯源定位至包含 `pack.mcmeta` 的根目录；拷贝至工作区时自动剥离原文件只读（Read-Only）属性并支持 Windows 超长路径（`\\?\`），杜绝权限报错。

---

## 快速上手 (Quick Start)

### 方式一：使用 Windows 便携版（推荐）
1. 前往右侧 **[Releases](../../releases)** 页面下载最新的 `PackSwitch_Portable.zip`。
2. 解压至任意非系统受限目录，双击运行主程序即可使用（无需安装 Python 环境）。
3. 拖入或选择需要转换的资源包（`.zip` 或文件夹），选择目标 Minecraft 版本并点击转换。

### 方式二：从源码运行
```bash
# 克隆仓库
git clone [https://github.com/R55600G/PackSwitch.git](https://github.com/R55600G/PackSwitch.git)
cd PackSwitch

# 创建独立虚拟环境并安装依赖
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 启动桌面端应用
python main.py
