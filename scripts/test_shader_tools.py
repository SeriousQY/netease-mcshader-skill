"""Automated unit and live ModernGL tests for netease-mcshader-skill tools."""
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

SCRIPTS_DIR = Path(__file__).resolve().parent
MODEL_DIR = SCRIPTS_DIR / 'model_to_shader'
sys.path.insert(0, str(SCRIPTS_DIR))
sys.path.insert(0, str(MODEL_DIR))

import generate as gen_mod
import rigid_animation as anim_mod
import export_rigid_tracks as track_mod
import render_sdf_preview as preview_mod


class ShaderToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _dummy_meta(self, encoding='8bit-linear'):
        return {
            'field_encoding': encoding,
            'dimensions': [16, 16, 16],
            'origin': [-1.1, -0.1, -1.1],
            'pitch': 0.125,
            'atlas': [72, 72],
            'tile': [18, 18],
            'columns': 4,
            'distance_range': 0.75,
            'steps': 64,
            'model_bounds': [[-1.0, 0.0, -1.0], [1.0, 2.0, 1.0]],
        }

    def test_generate_8bit_and_16bit_prefix_and_strict_es100_literals(self):
        for encoding, expected_filter, prefix in (
            ('8bit-linear', 'Bilinear', 'ms'),
            ('16bit-nearest', 'Nearest', 'turret'),
        ):
            out = self.root / ('gen_' + encoding)
            out.mkdir()
            gen_mod.generate(out, self._dummy_meta(encoding), 'demo', prefix=prefix)
            frag = (out / 'demo.fragment').read_text(encoding='utf-8')
            integ = json.loads((out / 'integration.json').read_text(encoding='utf-8'))
            self.assertEqual(integ['prefix'], prefix)
            self.assertEqual(integ['field_encoding'], encoding)
            self.assertEqual(integ['texture_bindings'][0]['filter'], expected_filter)
            self.assertIn('%sTrace(' % prefix, frag)
            self.assertIn('%s_GRID' % prefix.upper(), frag)
            # Ensure no spurious -16.0 LOD bias and no bare integer vec literals like vec3(0) or vec4(color,1).
            self.assertNotIn('-16.0', frag)
            self.assertNotIn('vec3(0)', frag)
            self.assertNotIn('vec4(color,1)', frag)

    def test_rigid_animation_encode_decode_and_prefix(self):
        times = np.linspace(0.0, 1.0, 17)
        transforms = np.broadcast_to(np.eye(4), (17, 2, 4, 4)).copy()
        angles = times * math.pi / 2.0
        transforms[:, 1, 0, 0] = np.cos(angles)
        transforms[:, 1, 2, 2] = np.cos(angles)
        transforms[:, 1, 0, 2] = np.sin(angles)
        transforms[:, 1, 2, 0] = -np.sin(angles)
        transforms[:, 1, 1, 3] = times * 0.5
        pixels, report = anim_mod.encode(times, transforms)
        self.assertLess(report['angular_quantization_error_degrees'], 0.02)
        self.assertLess(report['translation_quantization_error'], 1e-4)
        code = anim_mod.glsl(report, prefix='wing')
        self.assertIn('wingPose(', code)
        self.assertIn('wingRotate(', code)
        self.assertEqual(pixels.shape[1], 32)  # power of 2 >= 17

    def test_export_rigid_tracks_math(self):
        # Rotate +90 deg around Blender Z (= Y-up +Y) and translate +2 along Blender Z (= +2*scale along Y-up +Y).
        bind = np.broadcast_to(np.eye(4), (1, 4, 4)).copy()
        samples = np.broadcast_to(np.eye(4), (3, 1, 4, 4)).copy()
        # Frame 1: translate +2 along Blender Z
        samples[1, 0, 2, 3] = 2.0
        # Frame 2: rotate 90 deg around Blender Z
        samples[2, 0, 0, 0] = 0.0
        samples[2, 0, 0, 1] = -1.0
        samples[2, 0, 1, 0] = 1.0
        samples[2, 0, 1, 1] = 0.0
        out = track_mod.compute_relative_rigid_transforms(bind, samples, origin=[0.0, 0.0, 0.0], scale=0.5)
        self.assertTrue(np.allclose(out[0, 0], np.eye(4), atol=1e-6))
        self.assertTrue(np.allclose(out[1, 0, :3, 3], [0.0, 1.0, 0.0], atol=1e-6))
        # Det must be +1 and rotation orthonormal.
        rot = out[2, 0, :3, :3]
        self.assertAlmostEqual(float(np.linalg.det(rot)), 1.0, places=6)
        self.assertTrue(np.allclose(rot.T @ rot, np.eye(3), atol=1e-6))

    def test_preview_textured_shader_and_baseline_compare_and_nan_detection(self):
        # Generate a real textured fragment shader via generate.py and render it with render_sdf_preview.py!
        gen_dir = self.root / 'model_out'
        (gen_dir / 'textures').mkdir(parents=True)
        meta = self._dummy_meta('8bit-linear')
        gen_mod.generate(gen_dir, meta, 'demo', prefix='ms')
        # Create valid 72x72 dummy textures (sphere-ish distance in R, +Z normal in BA, colored material).
        field = np.zeros((72, 72, 4), dtype=np.uint8)
        field[..., 0] = 100   # inside/near surface
        field[..., 1] = 255
        field[..., 2] = 128
        field[..., 3] = 128
        Image.fromarray(field).save(gen_dir / 'textures' / 'field.png')
        mat = np.full((72, 72, 4), 200, dtype=np.uint8)
        mat[..., 1] = 80
        Image.fromarray(mat).save(gen_dir / 'textures' / 'material.png')

        base_out = self.root / 'preview_base'
        script = SCRIPTS_DIR / 'render_sdf_preview.py'
        cmd = [
            sys.executable, '-B', str(script),
            '--shader', str(gen_dir / 'demo.fragment'),
            '--texture', '3=' + str(gen_dir / 'textures' / 'field.png') + ':linear:clamp',
            '--texture', '4=' + str(gen_dir / 'textures' / 'material.png') + ':linear:clamp',
            '--width', '128', '--height', '72',
            '--times', '0', '1',
            '--gpu-samples', '2',
            '--out', str(base_out),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res.returncode, 0, res.stderr)
        base_report = json.loads((base_out / 'validation.json').read_text(encoding='utf-8'))
        self.assertEqual(base_report['status'], 'PASS')
        self.assertEqual(base_report['frames'][0]['non_finite_rgb_values'], 0)

        # Now run a second pass with --compare against base_out and a macro + uniform test.
        cur_out = self.root / 'preview_cur'
        res2 = subprocess.run(cmd[:-1] + [str(cur_out), '--compare', str(base_out)],
                              capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(res2.returncode, 0, res2.stderr)
        cur_report = json.loads((cur_out / 'validation.json').read_text(encoding='utf-8'))
        self.assertEqual(cur_report['comparison']['max_mae'], 0.0)
        self.assertTrue((cur_out / 'compare_contact.png').is_file())

        # Verify float32 FBO actually catches NaN/Inf output from a buggy shader at runtime!
        nan_shader = self.root / 'nan.fragment'
        nan_shader.write_text(
            '// __multiversion__\n'
            '#include "fragmentVersionCentroidUV.h"\n'
            'uniform vec4 EXTRA_VECTOR1;\n'
            'void main(){ float infv = 1.0 / EXTRA_VECTOR1.x; float nanv = sqrt(-1.0 - abs(EXTRA_VECTOR1.x)); gl_FragColor = vec4(infv, nanv, uv.y, 1.0); }\n',
            encoding='utf-8',
        )
        nan_out = self.root / 'preview_nan'
        res3 = subprocess.run(
            [sys.executable, '-B', str(script), '--shader', str(nan_shader),
             '--width', '32', '--height', '32', '--times', '0', '--gpu-samples', '1', '--out', str(nan_out)],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertNotEqual(res3.returncode, 0)
        nan_report = json.loads((nan_out / 'validation.json').read_text(encoding='utf-8'))
        self.assertEqual(nan_report['status'], 'FAIL')
        self.assertGreater(nan_report['frames'][0]['non_finite_rgb_values'], 0)


if __name__ == '__main__':
    unittest.main()
