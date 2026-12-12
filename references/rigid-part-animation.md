# 分部件距离场与刚体动画

当几何细节适合采样距离场，而动作主要由多个刚体部件运动组成时，按部件烘焙绑定姿态，再播放原始变换。运行时读取距离场及动画轨道，不逐帧遍历源三角形，也不为每个姿态重建整张距离场。

## 判断是否适用

- 核对每个顶点的有效骨骼影响及每个三角形的部件归属。全部顶点只受同一个骨骼驱动的部件，或普通节点刚体动画，可走此路线。
- 混合权重、跨骨骼三角形、形态键、布料和连续弯曲不属于严格刚体动画。先选择可接受的分组近似或其他变形方案，记录误差；不能直接取最大权重后宣称保留完整蒙皮。
- 对整段动作检查变换的正交性和行列式。旋转加平移可直接复用局部距离；缩放、反射和剪切需要单独处理。非均匀缩放不能套用刚体逆变换并保留原距离界。

## 绑定空间与源轨道

保留源逐面角 UV、法线、材质和三角形索引，将各部件放在同一个归一化绑定模型空间中烘焙。不要单独重新居中每个部件，却仍使用原全局动画矩阵。

以列向量为例，若绑定几何点为 `p = N * M * v`，动画点为 `p(t) = N * W_b(t) * G_b * v`，部件相对绑定姿态的刚体变换矩阵为：

```text
T_b(t) = N * C * W_b(t) * inverse(W_b(bind)) * inverse(C) * inverse(N)
```

其中 `C` 为 DCC 坐标系到右手 Y-up 坐标系的转换矩阵，`N` 为 `intermediate/scene.json` 记录的统一归一化矩阵（`origin`, `scale`）。

## 第一步：从 Blender 导出标准 `motion.npz`

本技能内置 `scripts/model_to_shader/export_rigid_tracks.py`，支持直接按对象名（节点刚体动画）或 `骨架名:骨骼名`（单骨骼刚体动画）采样导出：

```powershell
C:/Blender/blender.exe --background --factory-startup --python-exit-code 1 `
    --python scripts/model_to_shader/export_rigid_tracks.py -- `
    --input C:/assets/model.glb `
    --scene C:/output/bind/intermediate/scene.json `
    --parts Body LeftWing Armature:Turret `
    --start-frame 1 --end-frame 61 --bind-frame 1 --fps 30 `
    --output C:/output/motion.npz
```

该脚本自动按 `scene.json` 的 `normalization` 计算每个部件相对绑定帧的归一化刚体矩阵并保存 `motion.npz` 与 `motion.export.json`。

## 第二步：编码为 `animation.png` 与 `animation.glsl`

`scripts/model_to_shader/rigid_animation.py` 接收标准 `motion.npz`（`times[K]`、`transforms[K,B,4,4]`），校验刚体正交性后输出 RGBA8 动画图、严格兼容 GLSL ES 1.00 的采样函数（支持 `--prefix` 避免符号冲突）与量化误差报告：

```powershell
py -3 -B scripts/model_to_shader/rigid_animation.py C:/output/motion.npz C:/output/motion-encoded --prefix msa
```

输出目录必须新建或为空。`--translation-range` 可显式指定对称位移范围，默认覆盖实际位移；不足时报错，不截断动作。

编码为每部件四行、每帧八个 16-bit 标量：xyzw 四元数、xyz 平移、一个保留值。每 texel 的 RG、BA 各存一个高低字节对。宽度取覆盖帧数的 2 次幂，尾部补最后一帧。

## Shader 接入

1. 动画图按**线性 RGBA8 数据纹理**绑定，关闭 sRGB 转换和 mipmap，使用 **clamp、nearest**；严禁把 16-bit 字节对交给 `Bilinear` 插值。
2. 引入 `animation.glsl`，通过 `<prefix>Pose(texture, partIndex, clipSeconds, q, t)` 取姿态。离线统一相邻四元数半球，运行时再次按点积纠正符号并做 NLERP；若角速度误差过大，提高采样率。
3. 对每部件先算一次姿态，再将射线逆变换到绑定局部空间：`localOrigin = rotate(inverse(q), origin - t)`、`localDirection = rotate(inverse(q), direction)`，在该部件的绑定包围盒内求交，命中后法线转回模型空间。
4. 整体旋转与原动作使用独立速度；全屏和世界位置适配器复用同一几何、材质和动作代码，接入参数按 [MC 接入流程](mc-integration.md) 核验。

## 片段与验收

循环规则遵循源标记或用户要求。首尾不一致时不默认拼接或改往返，先核查报告中的 `endpoint_rotation_degrees` 与 `endpoint_translation_delta`。按[验收标准](acceptance.md)检查首、中、尾、关键极值、循环接缝，并分别测试“仅原动作”“仅整体旋转”“两者叠加”，可用 `scripts/render_sdf_preview.py --texture ... --gif` 导出连续预览和基线对比。
