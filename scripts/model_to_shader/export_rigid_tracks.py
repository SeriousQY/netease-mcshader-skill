"""Export sampled model-space rigid part transforms from Blender to motion.npz.

Usage (inside Blender background mode):
    blender --background --factory-startup --python-exit-code 1 \
        --python scripts/model_to_shader/export_rigid_tracks.py -- \
        --input model.glb --scene out/intermediate/scene.json \
        --parts PartA PartB --start-frame 1 --end-frame 31 \
        --fps 30 --bind-frame 1 --output motion.npz

Supports both scene object names (node rigid animation) and armature pose bone
names (`ArmatureName:BoneName`). Outputs normalized right-handed Y-up column
matrices T_b(t) = N * C * W_b(t) * inv(W_b(bind)) * inv(C) * inv(N) ready for
rigid_animation.py.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np


def _blender_to_yup_matrix():
    # Blender Z-up right-handed -> Y-up right-handed: (x, y, z) -> (x, z, -y)
    return np.array([
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, -1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ], dtype=float)


def _norm_matrix(origin, scale):
    n = np.eye(4, dtype=float)
    n[0, 0] = n[1, 1] = n[2, 2] = float(scale)
    n[:3, 3] = -np.asarray(origin, dtype=float) * float(scale)
    return n


def compute_relative_rigid_transforms(bind_world_mats, sample_world_mats, origin, scale):
    """Pure-NumPy helper (testable outside Blender) converting Blender Z-up world mats."""
    c = _blender_to_yup_matrix()
    n = _norm_matrix(origin, scale)
    nc = n @ c
    nc_inv = np.linalg.inv(nc)

    k, b = sample_world_mats.shape[:2]
    out = np.empty((k, b, 4, 4), dtype=float)
    for part in range(b):
        bind_inv = np.linalg.inv(bind_world_mats[part])
        for frame in range(k):
            delta_world = sample_world_mats[frame, part] @ bind_inv
            out[frame, part] = nc @ delta_world @ nc_inv
    return out


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='Source GLB/glTF/FBX/OBJ/BLEND')
    parser.add_argument('--scene', type=Path, required=True, help='intermediate/scene.json from convert.py')
    parser.add_argument('--parts', nargs='+', required=True, help='Object names or ArmatureName:BoneName targets')
    parser.add_argument('--start-frame', type=float, required=True)
    parser.add_argument('--end-frame', type=float, required=True)
    parser.add_argument('--bind-frame', type=float, help='Frame matching baked bind pose (default: start-frame)')
    parser.add_argument('--samples', type=int, help='Uniform sample count K >= 2 (default: round(end-start)+1)')
    parser.add_argument('--fps', type=float, default=30.0)
    parser.add_argument('--output', type=Path, required=True, help='Destination .npz file path')
    return parser.parse_args(argv)


def _import_source(bpy, path):
    ext = path.suffix.lower()
    if ext == '.blend':
        bpy.ops.wm.open_mainfile(filepath=str(path))
        return
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if ext in ('.glb', '.gltf'):
        bpy.ops.import_scene.gltf(filepath=str(path))
    elif ext == '.fbx':
        bpy.ops.import_scene.fbx(filepath=str(path))
    elif ext == '.obj':
        bpy.ops.wm.obj_import(filepath=str(path))
    else:
        raise ValueError('Unsupported input format for Blender track export: ' + ext)


def _eval_part_world_matrix(bpy, depsgraph, spec):
    if ':' in spec:
        arm_name, bone_name = spec.split(':', 1)
        arm = bpy.data.objects.get(arm_name)
        if arm is None or arm.type != 'ARMATURE':
            raise ValueError('Armature not found: ' + arm_name)
        arm_eval = arm.evaluated_get(depsgraph)
        pbone = arm_eval.pose.bones.get(bone_name)
        if pbone is None:
            raise ValueError('Pose bone not found: ' + spec)
        mat = arm_eval.matrix_world @ pbone.matrix
    else:
        obj = bpy.data.objects.get(spec)
        if obj is None:
            raise ValueError('Object not found: ' + spec)
        mat = obj.evaluated_get(depsgraph).matrix_world
    return np.array(mat, dtype=float)


def main(argv=None):
    if argv is None:
        argv = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else sys.argv[1:]
    args = parse_args(argv)
    import bpy

    scene_info = json.loads(args.scene.read_text(encoding='utf-8-sig'))
    norm = scene_info['normalization']
    origin, scale = norm['origin'], norm['scale']

    _import_source(bpy, args.input.resolve())
    scene = bpy.context.scene
    bind_frame = args.start_frame if args.bind_frame is None else args.bind_frame
    samples = args.samples if args.samples is not None else max(2, int(round(args.end_frame - args.start_frame)) + 1)
    if samples < 2 or args.end_frame <= args.start_frame or args.fps <= 0:
        raise ValueError('Require samples >= 2, end-frame > start-frame, and fps > 0')

    def set_frame(frame_float):
        whole = int(np.floor(frame_float))
        scene.frame_set(whole, subframe=float(frame_float - whole))
        return bpy.context.evaluated_depsgraph_get()

    dg_bind = set_frame(bind_frame)
    bind_mats = np.stack([_eval_part_world_matrix(bpy, dg_bind, spec) for spec in args.parts], axis=0)

    frames = np.linspace(args.start_frame, args.end_frame, samples)
    times = (frames - args.start_frame) / float(args.fps)
    sample_mats = np.empty((samples, len(args.parts), 4, 4), dtype=float)
    for i, f in enumerate(frames):
        dg = set_frame(f)
        for j, spec in enumerate(args.parts):
            sample_mats[i, j] = _eval_part_world_matrix(bpy, dg, spec)

    transforms = compute_relative_rigid_transforms(bind_mats, sample_mats, origin, scale)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(
        args.output,
        times=times.astype(np.float64),
        transforms=transforms.astype(np.float64),
        parts=np.array(args.parts),
    )
    meta = {
        'status': 'EXPORTED',
        'input': str(args.input.resolve()),
        'scene': str(args.scene.resolve()),
        'parts': args.parts,
        'bind_frame': bind_frame,
        'start_frame': args.start_frame,
        'end_frame': args.end_frame,
        'samples': samples,
        'fps': args.fps,
        'duration_seconds': float(times[-1] - times[0]),
        'output': str(args.output.resolve()),
    }
    report_path = args.output.with_suffix('.export.json')
    report_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
