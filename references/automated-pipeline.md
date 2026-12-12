# 通用模型转 Shader：可执行管线

## 适用范围与原理

入口是 `scripts/model_to_shader/convert.py`，所有脚本、GLSL 模板和依赖清单均随技能分发。

固定流程：导入并应用节点世界变换 → 右手 Y 向上、XZ 居中、底面 `Y=0`、最长边 `=2` → 最近三角面距离/重心 UV/法线采样 → 两张带 padding 的 2D atlas → 严格兼容 GLSL ES 1.00 的模型空间 GLSL 与全屏适配器 → 源三角网格对照与旋转预览。

- **距离编码（`--field-encoding`）**：
  - `8bit-linear`（默认）：单通道 `R` 存窄带 signed distance，硬件 `Bilinear` 插值完全单调，彻底消除 16-bit 跨 256 进位毛刺，且仅需 2 次采样。
  - `16bit-nearest`：双通道 `RG` 存 `uint16` 距离，搭配 `Nearest` 过滤并在 GLSL 内做 8 角点解包与三线性插值，兼顾高精度与零进位毛刺。
- **内外符号（`--signed-mode`）**：
  - `auto`（默认）：整网格水密时走 3 射线奇偶；非全水密时自动按连通三角分量拆分，封闭部件仍保留有符号距离，开放薄面走薄表面壳，不再因单处微小破洞拖垮整个主体。
  - `unsigned` / `signed`：显式强制壳模式或有符号模式。
- **全网格法线**：所有体素均写入最近三角面八面体法线，消除带外 `(0,0)` 伪法线 `(0,0,-1)` 串色污染。
- **多模型符号隔离（`--prefix`）**：默认 `ms`，合并多个模型到同一个 shader 时为每个模型指定唯一前缀（如 `--prefix wing`）。

## 本地安装

需要 64 位 Python 3.9+（建议 3.11/3.12）、Blender 4.5 与桌面 OpenGL 驱动；Windows 默认 `python` 若为 Python 2.7，统一用 `py -3`：

```powershell
py -3 -m venv .venv-mcshader
.\.venv-mcshader\Scripts\python.exe -m pip install -r references/requirements-bake.txt
```

Blender 自带 Python 需确认装有 `numpy`、`Pillow`（使用 Blender 内置解释器执行 `-m ensurepip` 后安装）。

ASCII FBX 使用独立 Python 3.11 环境（通过 `--fbx-python` 指定）：

```powershell
py -3.11 -m venv .fbx-venv
.\.fbx-venv\Scripts\python.exe -m pip install -r references/requirements-fbx.txt
```

## 运行

先 `--inspect-only` 核对导入，再生成，每次使用新输出目录：

```powershell
.\.venv-mcshader\Scripts\python.exe -B scripts/model_to_shader/convert.py C:/assets/model.glb C:/output/model-inspect --blender C:/Blender/blender.exe --inspect-only
.\.venv-mcshader\Scripts\python.exe -B scripts/model_to_shader/convert.py C:/assets/model.glb C:/output/model-medium --quality medium --prefix ship --blender C:/Blender/blender.exe
.\.venv-mcshader\Scripts\python.exe -B scripts/model_to_shader/convert.py C:/assets/model.fbx C:/output/model-fbx --quality medium --field-encoding 16bit-nearest --reader ufbx --fbx-python ./.fbx-venv/Scripts/python.exe --albedo C:/assets/color.jpg
```

生成完成后，可直接用本技能自带的 `scripts/render_sdf_preview.py` 做自定义分辨率、多时间点、浮点 NaN 检查或与旧版并排对比（见[离屏预览契约](preview-and-validation.md)）。

全部参数以 `py -3 -B scripts/model_to_shader/convert.py --help` 为准。有有效动画时须显式指定 `--pose-frame`（ufbx 可加 `--clip`、`--pose-fps`）；**本 CLI 输出静态姿态**，完整刚体动画见[分部件动画流程](rigid-part-animation.md)。

## 精度和预算

| 档位 | 最长网格边默认采样数 | 最大步数 | 用途 |
| --- | --- | --- | --- |
| low，默认 | 128 | 160 | 性能优先起点 |
| medium | 256 | 224 | 增加轮廓与材质细节 |
| high | 512 | 384 | 高精度采样，需检查显存与纹理尺寸 |

默认 atlas 最大边 `8192`、两张 RGBA8 atlas 解码显存预算 `256 MiB`，可通过 `--max-atlas` / `--max-mib` 显式调整。

## 输出契约

- `intermediate/mesh.npz`、`scene.json`、PNG：版本 1 归一化中间格式。
- `textures/field.png`：按 `field_encoding` 编码距离（`R` 或 `RG`）与全网格八面体法线（`BA`）；作为线性数据纹理上传，关闭 sRGB、压缩、翻转和 mipmap。
- `textures/material.png`：RGB 基础色，A 固定 255。
- `field.json`：schema v2，含 `field_encoding`、`sign_method`、网格参数、atlas 布局、内存与 SHA256。
- `model.glsl`：带指定 `--prefix` 前缀的严格 GLSL ES 1.00 模型空间函数。
- `<name>.fragment/.vertex` 与 `integration.json`：独立全屏适配器及纹理槽 3/4 过滤契约（`8bit-linear` 配 `Bilinear`，`16bit-nearest` 配 `Nearest`）。
- `validation/`、`report.json`、`import.log`：四方向对照图、并排图、48 帧旋转 GIF、编译与桌面 GPU 计时。

## 状态与退出码

| 状态 | 退出码 | 含义 |
| --- | --- | --- |
| `INSPECTED` | 0 | 导入检查完成 |
| `AUTOMATED_PASS` | 0 | 自动编译与桌面对照通过 |
| `BUILT_UNVALIDATED` | 0 | 显式 `--no-validate`，尚未验收 |
| `ERROR` | 1 | 参数、导入、材质、预算或执行失败 |
| 拒绝覆盖非空输出 | 2 | 保留原目录内容 |
| `VALIDATION_FAILED` | 3 | 资源已生成，但指标未通过 |

## 自动化测试与回归

- 轻量单测（无需 Blender/Open3D）：`py -3 -B -m unittest discover -s scripts -p "test_*.py"`
- 全链路回归（需 Blender + Open3D + FBX venv）：
  ```powershell
  .\.venv-mcshader\Scripts\python.exe -B scripts/model_to_shader/run_regression.py --blender C:/Blender/blender.exe --fbx-python ./.fbx-venv/Scripts/python.exe --work C:/output/model-shader-regression
  ```
