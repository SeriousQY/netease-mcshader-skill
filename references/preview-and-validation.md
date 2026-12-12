# 离屏预览与基线对比契约

## 环境

使用独立 Python 3.9+ 环境，依赖列于 `references/requirements.txt`（不要放入 ModSDK 行为包）。Windows 上若默认 `python` 指向 Python 2.7，务必使用 `py -3`：

```powershell
py -3 -m venv .venv-mcshader
.\.venv-mcshader\Scripts\python.exe -m pip install -r <skill_dir>/references/requirements.txt
```

需要桌面 OpenGL 3.3+ 驱动和可创建 standalone context 的 ModernGL 环境。

## 输入契约

脚本读取实际部署的 `.fragment` 文件，记录其 SHA256 与 UTF-8 BOM 状态。支持：

- Minecraft multiversion 风格，通过 `fragmentVersionCentroidUV.h` 使用 `uv`（若包含其他引擎 `#include`，传 `--headers <dir>` 展开）。
- `EXTRA_VECTOR1 = (elapsedSeconds, screenWidth, screenHeight, exposureOrSpeed)`。
- 任意额外 `uniform`（通过 `--uniform NAME=v0[,v1[,v2[,v3]]]` 显式传入）。
- 多纹理绑定 `TEXTURE_0..15`（通过 `--texture SLOT=PATH[:linear|nearest][:clamp|repeat]` 显式传入，默认 `linear:clamp`）。
- 布尔宏或带值宏（通过 `--define NAME` 或 `--define NAME=VALUE` 传入）。
- 输出使用 `gl_FragColor`。

任何未显式绑定的活跃 uniform 或 sampler 都会直接报错，避免静默产出误导图像。

## 常用命令

基础离屏渲染（含浮点 FBO NaN/Inf 检查与 GPU query 计时）：

```powershell
py -3 -B <skill_dir>/scripts/render_sdf_preview.py --shader <deployed-fragment> --out <out-dir>
```

预览 `convert.py` 生成的带距离场与材质图集的模型 shader（`8bit-linear` 用 `linear`，`16bit-nearest` 用 `nearest`）：

```powershell
py -3 -B <skill_dir>/scripts/render_sdf_preview.py `
    --shader <out>/converted_model.fragment `
    --texture 3=<out>/textures/field.png:linear:clamp `
    --texture 4=<out>/textures/material.png:linear:clamp `
    --exposure 20 --width 1920 --height 1080 --times 0 4.5 9 13.5 --out <preview-dir>
```

与基线目录并排对比（自动输出 `compare_00.png`、`compare_contact.png`、MAE/PSNR 与 GPU 中位耗时变化）：

```powershell
py -3 -B <skill_dir>/scripts/render_sdf_preview.py `
    --shader <new-fragment> --compare <baseline-preview-dir> --out <new-preview-dir>
```

严格引擎头文件 + `glslangValidator` 编译验证 + 5 秒 30 FPS GIF：

```powershell
py -3 -B <skill_dir>/scripts/render_sdf_preview.py `
    --shader <deployed-fragment> --headers <engine-headers> --glslang <glslangValidator.exe> `
    --gif --fps 30 --out <validation-dir>
```

更多选项见 `--help`。默认时长 5 秒，默认 6 个关键帧为 `0%、18%、29%、54%、65%、99%`，默认 GPU query 样本 5 次；若桌面驱动不支持 ES 兼容扩展但已通过 `--glslang` 严格检查，可传 `--skip-es-driver-check`。

## 判读与复现

1. **浮点非有限值检查**：脚本使用 `float32` 帧缓冲捕获关键帧，先统计 `NaN`/`Inf` 数量（`non_finite_rgb_values`），默认出现任意非有限像素即判 `FAIL`（可用 `--allow-nonfinite` 仅记录不中断）。
2. **人工看图不可省略**：实际打开 `contact.png`、关键帧或 `compare_contact.png` 检查构图、颜色、裁切与时间连续性；图片非空或编译通过只算前置门槛。
3. **重复与基线对比**：对比两版改动时必须保持分辨率、宏、uniform、纹理、采样时间与 GPU 条件完全一致；修改源码后必须重新产出新证据。
4. **计时与边界**：GPU time query 先 warm-up 再重复采样，且不含 framebuffer readback、PNG/GIF 编码或 Minecraft 合成开销。GIF 帧时长以 10ms 为单位，若编码器合并了完全相同的连续帧，报告会分别记录 `samples`、`frames`、`coalesced_frames`、`requested_duration_ms` 与 `encoded_duration_ms`。

此工具不模拟 Minecraft 材质发现、pass 顺序、游戏纹理绑定、深度合成、移动 GPU 架构或整帧 FPS；最终结论必须在目标游戏运行时验证。
