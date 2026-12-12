"""Render, validate, and compare MC-style fullscreen fragment shaders offscreen.

Python 3.9+ dependencies: moderngl, numpy, Pillow. Run --help for arguments.
Supports EXTRA_VECTOR1, custom uniforms, TEXTURE_0..7 bindings, valued macros,
float32 FBO NaN/Inf detection, optional engine headers / glslangValidator checks,
and baseline side-by-side visual/timing comparison.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if sys.version_info < (3, 9):
    raise SystemExit('render_sdf_preview.py requires Python 3.9+ (found %d.%d); run with `py -3`' % sys.version_info[:2])

import moderngl
import numpy as np
from PIL import Image, ImageDraw


def expand_includes(source, headers, stack=()):
    def replace_include(match):
        name = match.group(1)
        if headers is not None:
            candidate = headers / name
            if candidate.is_file():
                if name in stack:
                    raise ValueError('Shader include cycle: ' + name)
                return expand_includes(candidate.read_text(encoding='utf-8-sig'), headers, stack + (name,))
        if name == 'fragmentVersionCentroidUV.h':
            return ''
        raise ValueError('Unsupported engine include: ' + name + ' (pass --headers DIR to resolve)')

    return re.sub(r'^\s*#include\s+["<]([^">]+)[">][^\n]*', replace_include, source, flags=re.M)


def load_fragment(path, headers=None):
    raw = path.read_bytes()
    has_bom = raw.startswith(b'\xef\xbb\xbf')
    source = raw.decode('utf-8-sig')
    expanded = expand_includes(source, headers)
    if re.search(r'^\s*#(?:version|include)\b', expanded, flags=re.M):
        raise ValueError('Expected multiversion MC fragment without a #version or unresolved #include directive')
    return expanded, hashlib.sha256(raw).hexdigest(), has_bom


def format_defines(defines):
    lines = []
    for item in defines:
        if '=' in item:
            name, value = item.split('=', 1)
            lines.append('#define %s %s\n' % (name, value))
        else:
            lines.append('#define %s\n' % item)
    return ''.join(lines)


def build_sources(source, version, defines):
    body = format_defines(defines) + source
    if version == '100':
        vertex = (
            '#version 100\n'
            'attribute vec2 position; varying highp vec2 uv;\n'
            'void main(){uv=position*0.5+0.5;gl_Position=vec4(position,0.0,1.0);}\n'
        )
        fragment = (
            '#version 100\n'
            'precision highp float;\n'
            '#define LAYOUT_BINDING(x)\n'
            'varying highp vec2 uv;\n'
            + body
        )
    else:
        header = (
            '#version 300 es\nprecision highp float;\n'
            if version == '300 es'
            else '#version 330\n'
        )
        vertex = (
            header
            + 'in vec2 position; out vec2 uv;\n'
            + 'void main(){uv=position*0.5+0.5;gl_Position=vec4(position,0.0,1.0);}\n'
        )
        fragment = (
            header
            + '#define LAYOUT_BINDING(x)\n'
            + 'in vec2 uv; out vec4 previewColor;\n'
            + '#define texture2D texture\n'
            + re.sub(r'\bgl_FragColor\b', 'previewColor', body)
        )
    return vertex, fragment


def parse_texture_spec(spec):
    # Format: SLOT=PATH[:linear|nearest][:clamp|repeat]
    if '=' not in spec:
        raise ValueError('Invalid --texture spec (expected SLOT=PATH[:filter][:wrap]): ' + spec)
    slot_text, rest = spec.split('=', 1)
    slot = int(slot_text)
    if not 0 <= slot <= 15:
        raise ValueError('Texture slot must be within 0..15: ' + slot_text)
    filt, wrap = 'linear', 'clamp'
    tokens = rest.split(':')
    # Keep Windows drive letter like C:\... intact.
    path_tokens = list(tokens)
    while len(path_tokens) > 1 and path_tokens[-1].lower() in ('linear', 'nearest', 'clamp', 'repeat'):
        tag = path_tokens.pop().lower()
        if tag in ('linear', 'nearest'):
            filt = tag
        else:
            wrap = tag
    path = Path(':'.join(path_tokens))
    if not path.is_file():
        raise ValueError('Texture file not found: ' + str(path))
    return {'slot': slot, 'path': path.resolve(), 'filter': filt, 'wrap': wrap}


def parse_uniform_spec(spec):
    if '=' not in spec:
        raise ValueError('Invalid --uniform spec (expected NAME=v0[,v1...]): ' + spec)
    name, raw = spec.split('=', 1)
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name):
        raise ValueError('Invalid uniform identifier: ' + name)
    values = [float(x.strip()) for x in raw.split(',')]
    if not 1 <= len(values) <= 4 or any(not math.isfinite(v) for v in values):
        raise ValueError('Uniform values must be 1..4 finite floats: ' + spec)
    return name, (values[0] if len(values) == 1 else tuple(values))


def parse_define_spec(spec):
    if '=' in spec:
        name, value = spec.split('=', 1)
        if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name) or not value.strip() or '\n' in value or '\r' in value:
            raise ValueError('Invalid --define NAME=VALUE: ' + spec)
        return name + '=' + value.strip()
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', spec):
        raise ValueError('Invalid --define macro name: ' + spec)
    return spec


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--shader', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--width', type=int, default=960)
    parser.add_argument('--height', type=int, default=540)
    parser.add_argument('--duration', type=float, default=5.0)
    parser.add_argument('--times', type=float, nargs='+',
                        help='Keyframe times in seconds (default: six samples)')
    parser.add_argument('--exposure', type=float, default=1.15,
                        help='EXTRA_VECTOR1.w value (exposure or degrees/sec depending on shader)')
    parser.add_argument('--define', action='append', default=[],
                        help='Preview macro: NAME or NAME=VALUE (repeatable)')
    parser.add_argument('--texture', action='append', default=[],
                        help='Bind texture: SLOT=PATH[:linear|nearest][:clamp|repeat] (repeatable)')
    parser.add_argument('--uniform', action='append', default=[],
                        help='Extra float/vec uniform: NAME=v0[,v1[,v2[,v3]]] (repeatable)')
    parser.add_argument('--headers', type=Path,
                        help='Optional MC engine GLSL headers directory for #include expansion')
    parser.add_argument('--glslang', type=Path,
                        help='Optional glslangValidator executable for strict GLSL 100/300 es/330 validation')
    parser.add_argument('--skip-es-driver-check', action='store_true',
                        help='Skip desktop OpenGL driver compile for 100/300 es profiles (useful on drivers lacking ES compat)')
    parser.add_argument('--allow-nonfinite', action='store_true',
                        help='Report NaN/Inf pixels without failing the run')
    parser.add_argument('--compare', type=Path,
                        help='Baseline output directory (containing validation.json & frame_*.png) for side-by-side diff')
    parser.add_argument('--gpu-samples', type=int, default=5)
    parser.add_argument('--gif', action='store_true')
    parser.add_argument('--fps', type=int, default=30)
    args = parser.parse_args(argv)
    if min(args.width, args.height, args.gpu_samples, args.fps) <= 0:
        parser.error('dimensions, gpu-samples and fps must be positive')
    if not math.isfinite(args.duration) or args.duration <= 0:
        parser.error('duration must be positive and finite')
    if not math.isfinite(args.exposure):
        parser.error('exposure must be finite')
    try:
        args.define = [parse_define_spec(item) for item in args.define]
        args.textures = [parse_texture_spec(item) for item in args.texture]
        args.uniforms = dict(parse_uniform_spec(item) for item in args.uniform)
    except ValueError as error:
        parser.error(str(error))
    if args.times is None:
        args.times = [args.duration * fraction for fraction in (0.0, 0.18, 0.29, 0.54, 0.65, 0.99)]
    if any(not math.isfinite(t) or t < 0 or t > args.duration for t in args.times):
        parser.error('keyframe times must be finite and within 0..duration')
    if args.gif:
        target_ticks = round(args.duration * 100)
        samples = max(1, round(args.duration * args.fps))
        if args.fps > 100 or target_ticks < 1 or samples > target_ticks:
            parser.error('GIF requires 1..100 fps and at least one 10ms tick per sample')
        if abs(target_ticks / 100 - args.duration) > 1e-7:
            parser.error('GIF duration must be a multiple of 10ms')
    return args


def save_contact(images, labels, path, columns=3):
    columns = min(columns, len(images))
    rows = math.ceil(len(images) / columns)
    thumb_width = 480
    thumb_height = max(1, round(thumb_width * images[0].height / images[0].width))
    contact = Image.new('RGB', (columns * thumb_width, rows * (thumb_height + 24)), '#080c14')
    draw = ImageDraw.Draw(contact)
    for index, (label, frame) in enumerate(zip(labels, images)):
        x, y = (index % columns) * thumb_width, (index // columns) * (thumb_height + 24)
        contact.paste(frame.resize((thumb_width, thumb_height), Image.Resampling.LANCZOS), (x, y + 24))
        draw.text((x + 10, y + 5), label, fill='white')
    contact.save(path)


def run_glslang(validator, vertex, fragment):
    with tempfile.TemporaryDirectory(prefix='mc_shader_preview_') as tmp:
        for stage, code in (('vert', vertex), ('frag', fragment)):
            target = Path(tmp) / ('shader.' + stage)
            target.write_text(code, encoding='utf-8')
            proc = subprocess.run([str(validator), '-S', stage, str(target)],
                                  capture_output=True, text=True)
            if proc.returncode != 0:
                return 'FAIL: ' + (proc.stdout + proc.stderr).strip()
    return 'PASS'


def compare_with_baseline(baseline_dir, out_dir, frames_info, current_images, gpu_ms_by_time):
    baseline_json = baseline_dir / 'validation.json'
    if not baseline_json.is_file():
        raise ValueError('Baseline validation.json not found in: ' + str(baseline_dir))
    base_report = json.loads(baseline_json.read_text(encoding='utf-8'))
    base_frames = base_report.get('frames', [])
    if len(base_frames) != len(frames_info):
        raise ValueError('Frame count mismatch between baseline (%d) and current (%d)' %
                         (len(base_frames), len(frames_info)))
    base_gpu = base_report.get('gpu_ms_by_time', {})
    rows = []
    panels = []
    for index, (cur_meta, cur_img, base_meta) in enumerate(zip(frames_info, current_images, base_frames)):
        base_path = baseline_dir / base_meta['file']
        if not base_path.is_file():
            raise ValueError('Missing baseline frame: ' + str(base_path))
        with Image.open(base_path) as im:
            base_img = im.convert('RGB')
        if base_img.size != cur_img.size:
            raise ValueError('Resolution mismatch on frame %d: baseline=%r current=%r' %
                             (index, base_img.size, cur_img.size))
        a = np.asarray(base_img, dtype=np.float32) / 255.0
        b = np.asarray(cur_img, dtype=np.float32) / 255.0
        diff = np.abs(a - b)
        mae = float(diff.mean())
        mse = float((diff * diff).mean())
        max_diff = float(diff.max())
        psnr = float('inf') if mse == 0.0 else float(10.0 * math.log10(1.0 / mse))

        # Build 3-column strip: baseline | current | 8x amplified abs diff
        w, h = cur_img.size
        amp = np.rint(np.clip(diff * 8.0, 0.0, 1.0) * 255.0).astype(np.uint8)
        diff_img = Image.fromarray(amp, mode='RGB')
        strip = Image.new('RGB', (w * 3, h + 24), '#080c14')
        draw = ImageDraw.Draw(strip)
        strip.paste(base_img, (0, 24))
        strip.paste(cur_img, (w, 24))
        strip.paste(diff_img, (w * 2, 24))
        t_label = '%.3fs' % cur_meta['seconds']
        draw.text((8, 5), 'Baseline ' + t_label, fill='white')
        draw.text((w + 8, 5), 'Current ' + t_label, fill='white')
        psnr_str = 'inf' if math.isinf(psnr) else ('%.2f dB' % psnr)
        draw.text((w * 2 + 8, 5), '8x Diff | MAE %.5f | PSNR %s' % (mae, psnr_str), fill='white')
        compare_name = 'compare_%02d.png' % index
        strip.save(out_dir / compare_name)
        panels.append((strip, '%s MAE=%.5f' % (t_label, mae)))

        t_key = str(cur_meta['seconds'])
        gpu_delta = None
        if t_key in gpu_ms_by_time and t_key in base_gpu:
            gpu_delta = round(gpu_ms_by_time[t_key]['median'] - base_gpu[t_key]['median'], 4)
        rows.append({
            'seconds': cur_meta['seconds'],
            'compare_file': compare_name,
            'mae': round(mae, 6),
            'max_abs_diff': round(max_diff, 6),
            'psnr_db': None if math.isinf(psnr) else round(psnr, 3),
            'identical': mse == 0.0,
            'gpu_median_delta_ms': gpu_delta,
        })

    # Stack compare strips vertically into compare_contact.png
    thumb_w = 960
    thumb_h = max(1, round(thumb_w * panels[0][0].height / panels[0][0].width))
    contact = Image.new('RGB', (thumb_w, thumb_h * len(panels)), '#080c14')
    for idx, (strip, _) in enumerate(panels):
        contact.paste(strip.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS), (0, idx * thumb_h))
    contact.save(out_dir / 'compare_contact.png')
    return {
        'baseline_dir': str(baseline_dir.resolve()),
        'baseline_sha256': base_report.get('shader_sha256'),
        'contact_file': 'compare_contact.png',
        'mean_mae': round(float(np.mean([r['mae'] for r in rows])), 6),
        'max_mae': round(float(np.max([r['mae'] for r in rows])), 6),
        'frames': rows,
    }


def main(argv=None):
    args = arguments(argv)
    source, digest, has_bom = load_fragment(args.shader, args.headers)
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        'status': 'RUNNING',
        'shader': str(args.shader.resolve()),
        'shader_sha256': digest,
        'shader_has_utf8_bom': has_bom,
        'resolution': [args.width, args.height],
        'duration_seconds': args.duration,
        'exposure': args.exposure,
        'preview_defines': args.define,
        'extra_uniforms': {k: list(v) if isinstance(v, tuple) else v for k, v in args.uniforms.items()},
        'textures': [{'slot': t['slot'], 'path': str(t['path']), 'filter': t['filter'], 'wrap': t['wrap']}
                     for t in args.textures],
        'actual_engine_headers': bool(args.headers),
        'compile': {},
        'minecraft_runtime_tested': False,
        'timing_scope': 'standalone OpenGL GPU draw only; excludes readback/encoding and Minecraft runtime',
        'gpu_ms_by_time': {},
        'frames': [],
    }
    ctx = None
    resources = []
    try:
        ctx = moderngl.create_standalone_context(require=330)
        report['renderer'] = ctx.info.get('GL_RENDERER')
        report['gl_version'] = ctx.info.get('GL_VERSION')

        compile_failed = False
        for version in ('100', '300 es', '330'):
            vertex, fragment = build_sources(source, version, args.define)
            entry = {}
            if args.glslang:
                entry['glslang'] = run_glslang(args.glslang, vertex, fragment)
                if entry['glslang'] != 'PASS':
                    compile_failed = True
            if args.skip_es_driver_check and version in ('100', '300 es'):
                entry['driver'] = 'SKIPPED'
            else:
                try:
                    test_prog = ctx.program(vertex_shader=vertex, fragment_shader=fragment)
                    test_prog.release()
                    entry['driver'] = 'PASS on desktop driver'
                except Exception as error:
                    entry['driver'] = 'FAIL: ' + str(error)
                    # Only fail on ES desktop driver error if glslang did not already validate it.
                    if version == '330' or entry.get('glslang') != 'PASS':
                        compile_failed = True
            report['compile'][version] = entry
        if compile_failed:
            raise RuntimeError('Shader compilation failed; see validation.json')

        vertex, fragment = build_sources(source, '330', args.define)
        program = ctx.program(vertex_shader=vertex, fragment_shader=fragment)
        resources.append(program)

        # Bind textures and verify active uniforms explicitly (no silent unbound samplers/uniforms).
        bound_slots = {}
        for tex in args.textures:
            with Image.open(tex['path']) as im:
                rgba = im.convert('RGBA')
                gl_tex = ctx.texture(rgba.size, 4, rgba.tobytes())
            gl_filter = moderngl.LINEAR if tex['filter'] == 'linear' else moderngl.NEAREST
            gl_tex.filter = (gl_filter, gl_filter)
            gl_tex.repeat_x = gl_tex.repeat_y = (tex['wrap'] == 'repeat')
            gl_tex.use(location=tex['slot'])
            resources.append(gl_tex)
            bound_slots[tex['slot']] = gl_tex

        active_uniforms = {name for name in program if isinstance(program[name], moderngl.Uniform)}
        expected_uniforms = set(args.uniforms.keys())
        if 'EXTRA_VECTOR1' in active_uniforms:
            expected_uniforms.add('EXTRA_VECTOR1')
        for slot in bound_slots:
            sampler_name = 'TEXTURE_%d' % slot
            if sampler_name in active_uniforms:
                program[sampler_name].value = slot
                expected_uniforms.add(sampler_name)

        missing = sorted(active_uniforms - expected_uniforms)
        if missing:
            raise ValueError('Unbound active uniforms/samplers: %r (pass --uniform or --texture)' % (missing,))
        for name, value in args.uniforms.items():
            if name in active_uniforms:
                program[name].value = value

        quad = np.array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1], dtype='f4')
        vbo = ctx.buffer(quad.tobytes())
        vao = ctx.simple_vertex_array(program, vbo, 'position')
        fbo_tex = ctx.texture((args.width, args.height), 4, dtype='f4')
        fbo = ctx.framebuffer(color_attachments=[fbo_tex])
        resources.extend([vao, vbo, fbo, fbo_tex])

        fbo.use()
        ctx.viewport = (0, 0, args.width, args.height)
        ctx.disable(moderngl.DEPTH_TEST | moderngl.BLEND)

        def draw(seconds):
            if 'EXTRA_VECTOR1' in active_uniforms:
                program['EXTRA_VECTOR1'].value = (
                    float(seconds), float(args.width), float(args.height), float(args.exposure)
                )
            vao.render(mode=moderngl.TRIANGLES, vertices=6)

        def capture_float(seconds):
            draw(seconds)
            raw = fbo.read(components=4, dtype='f4', alignment=1)
            arr = np.frombuffer(raw, dtype=np.float32).reshape((args.height, args.width, 4))
            arr = arr[::-1]  # flip vertically to top-down image layout
            non_finite = int((~np.isfinite(arr[..., :3])).sum())
            clamped = np.rint(np.clip(np.nan_to_num(arr[..., :3], nan=0.0, posinf=1.0, neginf=0.0), 0.0, 1.0) * 255.0).astype(np.uint8)
            return Image.fromarray(clamped, mode='RGB'), non_finite

        images = []
        total_non_finite = 0
        for index, seconds in enumerate(args.times):
            frame, non_finite = capture_float(seconds)
            total_non_finite += non_finite
            images.append(frame)
            filename = 'frame_%02d_%05dms.png' % (index, round(seconds * 1000))
            frame.save(args.out / filename)
            pixels = np.asarray(frame)
            dyn_range = int(pixels.max()) - int(pixels.min())
            report['frames'].append({
                'seconds': seconds,
                'file': filename,
                'dynamic_range_rgb': dyn_range,
                'all_black': bool(int(pixels.max()) == 0),
                'non_finite_rgb_values': non_finite,
            })
            for _ in range(2):
                draw(seconds)
            ctx.finish()
            timings = []
            for _ in range(args.gpu_samples):
                with ctx.query(time=True) as query:
                    draw(seconds)
                ctx.finish()
                timings.append(query.elapsed / 1_000_000.0)
            report['gpu_ms_by_time'][str(seconds)] = {
                'samples': len(timings),
                'median': round(float(np.median(timings)), 4),
                'min': round(min(timings), 4),
                'max': round(max(timings), 4),
            }
        save_contact(images, ['%.3f s' % t for t in args.times], args.out / 'contact.png')

        if args.compare:
            report['comparison'] = compare_with_baseline(
                args.compare, args.out, report['frames'], images, report['gpu_ms_by_time']
            )

        if args.gif:
            count = max(1, round(args.duration * args.fps))
            ticks = round(args.duration * 100)
            frames = []
            for index in range(count):
                frame, _ = capture_float(index * args.duration / count)
                frame.thumbnail((640, 640), Image.Resampling.LANCZOS)
                frames.append(frame.quantize(colors=192))
            durations = [10 * (round((i + 1) * ticks / count) - round(i * ticks / count))
                         for i in range(count)]
            gif_path = args.out / 'orbit.gif'
            frames[0].save(gif_path, save_all=True, append_images=frames[1:],
                           duration=durations, loop=0, disposal=2, optimize=False)
            with Image.open(gif_path) as encoded:
                encoded_ms = 0
                for index in range(encoded.n_frames):
                    encoded.seek(index)
                    encoded_ms += int(encoded.info.get('duration', 0))
                report['gif'] = {
                    'file': gif_path.name,
                    'samples': count,
                    'frames': encoded.n_frames,
                    'coalesced_frames': count - encoded.n_frames,
                    'requested_duration_ms': ticks * 10,
                    'encoded_duration_ms': encoded_ms,
                    'encoded_resolution': list(encoded.size),
                }
            if encoded.n_frames == count and encoded_ms != ticks * 10:
                raise RuntimeError('Encoded GIF duration (%dms) differs from requested (%dms)' %
                                   (encoded_ms, ticks * 10))

        if total_non_finite > 0 and not args.allow_nonfinite:
            raise RuntimeError('Detected %d non-finite (NaN/Inf) RGB output values across keyframes' % total_non_finite)
        report['status'] = 'PASS'
    except Exception as error:
        report['status'] = 'FAIL'
        report['error'] = str(error)
        raise
    finally:
        for obj in reversed(resources):
            try:
                obj.release()
            except Exception:
                pass
        if ctx is not None:
            ctx.release()
        (args.out / 'validation.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
