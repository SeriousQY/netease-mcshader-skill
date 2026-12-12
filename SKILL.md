---
name: netease-mcshader-skill
description: "网易 Minecraft ModSDK Shader 工程一体化技能：支持全屏 Fragment Shader 桌面 OpenGL 离屏渲染、浮点 NaN 检测、基线画面与 GPU 耗时对比，以及将 GLB/glTF、FBX、OBJ 或 Bedrock geo.json 模型重建为严格兼容 GLSL ES 1.00/300 es 的 MC ModSDK Shader（含距离场烘焙、刚体动画导出与编码、契约校验与游戏接入流程）。"
---

# 网易 Minecraft ModSDK Shader 工程（模型重建 + 离屏渲染预览）

**TRIGGER** — 在以下任一情况下，**自动加载本 skill** 并按对应模式执行：

1. **离屏预览 / 对比 / 性能分析**：用户要求离屏渲染 MC 全屏 fragment shader、生成关键帧/联系图/GIF、对比两版 shader 画面差异（MAE/PSNR/热力图）或测量桌面 GPU 渲染耗时。
2. **3D 模型转 Shader**：用户要求将 GLB/glTF、FBX、OBJ、Bedrock `geo.json` 或 `bbmodel` 重建为 Minecraft ModSDK shader（距离场 atlas 或解析 SDF），或处理分部件刚体动画轨道编码。
3. **Shader 契约与接入校验**：用户需要核对 GLSL 常量与烘焙元数据、检查 `TEXTURE_*`/`EXTRA_VECTOR*` 绑定或按网易 ModSDK 后处理生命周期接入独立模型 shader。

> **Windows / 网易 ModSDK 环境提醒**：若本机默认 `python` 指向 Python 2.7，运行本技能脚本务必显式使用 **`py -3`**（Python 3.9+ 独立虚拟环境），且**严禁将桌面依赖放入 ModSDK 行为包**。

---

## 模式选择

### 模式 A：独立 Shader 离屏渲染、校验与对比
适用于已有或刚生成的 MC 风格全屏 `.fragment`（支持 `EXTRA_VECTOR1`、自定义 `--uniform`、`TEXTURE_0..7` 贴图绑定、`--define K=V`、可选 `--headers` 与 `--glslang`）：

1. 核对实际部署的 fragment 源码、`EXTRA_VECTOR1` 布局、纹理槽位与活跃宏。
2. 阅读[离屏预览与对比契约](references/preview-and-validation.md)，确认依赖已安装于独立 Python 3 环境（[requirements.txt](references/requirements.txt)）。
3. 运行 `py -3 -B <skill_dir>/scripts/render_sdf_preview.py` 输出关键帧 PNG、联系图、可选 GIF、浮点 FBO NaN/Inf 检查与 GPU query 耗时报告（`validation.json`）。
4. 对比两版改动时，通过 `--compare <baseline-dir>` 自动产出并排对比图、8x 差异热力图、MAE/PSNR 与 GPU 中位耗时变化。
5. 始终区分桌面 GPU query 与目标 Minecraft 运行时真机 FPS；最终兼容、合成与性能必须在游戏内实测。

### 模式 B：3D 模型重建为 Minecraft ModSDK Shader
先读[默认验收标准](references/acceptance.md)，记录用户标准或默认标准，再按模型类型选路：

- **静态 GLB/glTF、FBX、OBJ 或指定姿态定格**：优先走[通用转换 CLI](references/automated-pipeline.md)（`scripts/model_to_shader/convert.py`）。先 `--inspect-only` 核对导入信息再转换；默认采用 `8bit-linear` 窄带距离编码（防 16-bit 硬件双线性进位毛刺），高精度需求可切 `--field-encoding 16bit-nearest`；合并多模型时用 `--prefix` 隔离 GLSL 符号；非全水密模型默认按连通分量分别判符号（`--signed-mode auto`）。生成后的 `.fragment` 可直接交给模式 A 的 `render_sdf_preview.py --texture 3=... --texture 4=...` 做多分辨率与版本对比。
- **复杂网格含刚体骨骼/节点动画**：按[分部件距离场与刚体动画](references/rigid-part-animation.md)先用 `scripts/model_to_shader/export_rigid_tracks.py` 从 Blender 导出归一化 `motion.npz`，再运行 `scripts/model_to_shader/rigid_animation.py` 编码为 `animation.png` 与 `animation.glsl`。
- **设备预算极紧或程序几何**：按[解析 SDF 重建方法](references/reconstruction.md)适配。
- **Bedrock `geo.json` / Cuboid `bbmodel` / 自定义图集**：按[导入与图集校验](references/import-and-atlas-checks.md)与 `scripts/check_shader_contract.py` 核对旋转顺序、父链与部署采样常量。
- 若用户目标仅是常规网格渲染，直接使用项目已有几何模型渲染管线，不强转 shader。

---

## 执行流程（模型重建）

1. **盘点源数据**：核对对象/骨骼、面数、包围盒、单位、轴向、父子变换、材质、贴图与动画轨道（不凭扩展名猜测）。
2. **统一坐标映射**：先应用父级、旋转与缩放，再统一到右手 Y 向上、XZ 居中、底面 `Y=0`、最长边 `=2` 的模型空间。
3. **生成与自检**：
   - 自动路线运行 `convert.py`（未指定精度时默认 `low` 性能优先），核查 `report.json`；缺图、缺 UV、透明材质、超预算与验证失败须显式处理。
   - 解析路线写出部件与动作计划，先灰模对照再补细节。
4. **视觉与时间复核**：实际查看并排对照图（`source_vs_shader.png` / `compare_contact.png`）与连续旋转/动作预览，必要时补充顶底或掠射角；失败项修正后重跑生成新证据。
5. **MC 接入与游戏内验证**：按[MC 接入流程](references/mc-integration.md)配置独立 pass/material 与生命周期（同步遵守网易双包规范：`materials/` 与 `shaders/` 不加隔离目录、文件 UTF-8 无 BOM、客户端脚本兼容 Python 2.7），再按[游戏内验证](references/game-validation.md)检查真机画面与帧率。
6. **分层交付**：分别报告“静态/编译检查”“桌面离屏检查”“Minecraft 运行时检查”“用户视觉确认”；`AUTOMATED_PASS` / `PASS` 仅代表桌面检查通过，CLI 不自动修改游戏包。

---

## 核心约束

- 面向网易移动/桌面双端生成的 GLSL 必须满足严格 **GLSL ES 1.00** 语法（所有浮点字面量写 `.0`，不向无 mipmap 数据纹理传无效 LOD bias）。
- 对高面数网格按结构拆件或烘焙距离场，不把大量三角形直接展开为逐面 GLSL 循环。
- 全局与部件包围体需覆盖全部静态几何与动画轨迹；薄板、孔隙和掠射角单独复查。
- 刚体变换使用统一矩阵约定；非均匀缩放与蒙皮形变会破坏等距性，需保守步长或另选方案。

延伸参考：[解析 SDF 方法](references/reconstruction.md) · [代表性实现模式](references/implementation-patterns.md) · [导入工具与案例参考](references/tools-and-cases.md)
