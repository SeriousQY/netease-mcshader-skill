# netease-mcshader-skill

网易 Minecraft 中国版 ModSDK / MCStudio 的一体化 Shader 工程技能，整合了**桌面 OpenGL 离屏预览与基线对比**以及**3D 模型转 ModSDK Shader**两条完整管线。

## 核心能力

1. **全屏 Shader 离屏预览、NaN 检测与基线对比**（`scripts/render_sdf_preview.py`）
   - 支持 `EXTRA_VECTOR1`、自定义 `--uniform`、`TEXTURE_0..15` 多纹理绑定（`linear`/`nearest`、`clamp`/`repeat`）与 `--define NAME=VALUE`。
   - 支持 `--headers` 真实引擎头文件展开与 `--glslang`（`glslangValidator`）严格检查 `100` / `300 es` / `330`。
   - 使用 **float32 FBO** 真实检测着色器输出的 `NaN` / `Inf` 非有限像素与全黑帧。
   - 内置 `--compare <baseline-dir>`：自动生成并排图 + 8x 差异热力图，输出 MAE、PSNR、最大偏差与 GPU query 耗时变化。
   - 生成关键帧 PNG、联系图、可选循环 GIF 与 `validation.json` 报告。

2. **3D 模型转 MC ModSDK Shader**（`scripts/model_to_shader/`）
   - 支持 GLB/glTF、OBJ+MTL、二进制/ASCII FBX（Blender 4.5 与 ufbx 双适配器）。
   - **距离场编码双模式**：
     - `8bit-linear`（默认）：单通道窄带距离，硬件 `Bilinear` 安全无 256 进位毛刺；
     - `16bit-nearest`：双通道 16-bit 高精度距离，配 `Nearest` 过滤与 GLSL 8 点三线性解包。
   - **按连通分量智能判符号**（`--signed-mode auto`）：网格局部开口不破坏封闭主体的有符号距离；全网格写最近面八面体法线，消除带外假法线污染。
   - 严格 **GLSL ES 1.00** 浮点字面量输出，支持 `--prefix` 隔离符号以便单 shader 合并多模型。
   - 配套 **Blender 刚体动画轨道导出器**（`export_rigid_tracks.py`）与 **16-bit 动画图集编码器**（`rigid_animation.py`）。
   - 内置 GLSL 常量与图集契约校验工具（`scripts/check_shader_contract.py`）。

## 快速开始（Windows / Python 3.9+）

> 若系统默认 `python` 为网易 ModSDK 使用的 Python 2.7，请始终用 `py -3` 创建独立虚拟环境（勿将桌面依赖放入行为包）。

```powershell
# 1. 创建独立 Python 3 虚拟环境（基础预览 + 动画编码）
py -3 -m venv .venv-mcshader
.\.venv-mcshader\Scripts\python.exe -m pip install -r references/requirements.txt

# 2. 如需 3D 模型自动烘焙与三角网格对照，额外安装 Open3D
.\.venv-mcshader\Scripts\python.exe -m pip install -r references/requirements-bake.txt

# 3. 离屏预览（支持贴图、自定义 uniform 与基线对比）
.\.venv-mcshader\Scripts\python.exe -B scripts/render_sdf_preview.py `
    --shader path/to/model.fragment `
    --texture 3=path/to/field.png:linear:clamp `
    --texture 4=path/to/material.png:linear:clamp `
    --out out/preview

# 4. 运行内置单元测试
.\.venv-mcshader\Scripts\python.exe -B -m unittest discover -s scripts -p "test_*.py"
```

## 目录结构

- `SKILL.md`：技能主说明、触发规则与工作流
- `references/`：离屏预览契约、自动化管线、验收标准、刚体动画、MC 接入、游戏内验证与依赖清单
- `scripts/render_sdf_preview.py`：统一离屏渲染、编译检查、NaN 检测与基线对比工具
- `scripts/check_shader_contract.py`：自定义图集常量与 PNG 尺寸契约校验器
- `scripts/model_to_shader/`：模型导入、距离场烘焙、GLSL 代码生成、刚体动画导出/编码与对照验证管线
- `scripts/test_*.py`：契约校验与工具链自动化单测

## License

MIT
