"""Generic mesh -> padded 2D distance/material atlases. Offline Open3D."""
import math
from pathlib import Path
import time
import numpy as np
from PIL import Image
import open3d as o3d
from common import load_scene, surface, unit, write_json, digest


def oct_encode(n):
    n = n / np.maximum(np.abs(n).sum(1, keepdims=True), 1e-12)
    xy = n[:, :2].copy()
    lower = n[:, 2] < 0
    xy[lower] = (1.0 - np.abs(xy[lower, ::-1])) * np.where(xy[lower] >= 0, 1.0, -1.0)
    return np.rint((xy * 0.5 + 0.5) * 255.0).clip(0, 255).astype('u1')


def build_sign_evaluators(mesh, threads, signed_mode):
    """Build per-component occupancy evaluators so one open part does not break closed bodies."""
    vertices = mesh['vertices']
    faces = mesh['faces']
    if signed_mode == 'unsigned':
        return [], False, 'unsigned surface shell (explicit --signed-mode unsigned)'

    legacy = o3d.geometry.TriangleMesh(
        o3d.utility.Vector3dVector(vertices.astype(float)),
        o3d.utility.Vector3iVector(faces.astype('i4')),
    )
    legacy.remove_duplicated_vertices()
    whole_watertight = bool(legacy.is_watertight())
    if signed_mode == 'signed':
        whole_scene = o3d.t.geometry.RaycastingScene(nthreads=threads)
        whole_scene.add_triangles(
            o3d.core.Tensor(vertices, dtype=o3d.core.Dtype.Float32),
            o3d.core.Tensor(faces, dtype=o3d.core.Dtype.UInt32),
        )
        return [whole_scene], whole_watertight, '3-ray parity (forced --signed-mode signed)'

    if whole_watertight:
        return 'WHOLE', True, '3-ray parity with thin shell (watertight mesh)'

    # Split into connected triangle components so watertight parts still get true signed distance.
    clusters, cluster_counts, _ = legacy.cluster_connected_triangles()
    clusters = np.asarray(clusters)
    closed_scenes = []
    closed_tris = 0
    open_components = 0
    for cid in range(len(cluster_counts)):
        mask = clusters == cid
        sub_faces = faces[mask]
        sub_legacy = o3d.geometry.TriangleMesh(
            o3d.utility.Vector3dVector(vertices.astype(float)),
            o3d.utility.Vector3iVector(sub_faces.astype('i4')),
        )
        sub_legacy.remove_duplicated_vertices()
        sub_legacy.remove_unreferenced_vertices()
        if sub_legacy.is_watertight():
            sc = o3d.t.geometry.RaycastingScene(nthreads=threads)
            sc.add_triangles(
                o3d.core.Tensor(vertices, dtype=o3d.core.Dtype.Float32),
                o3d.core.Tensor(sub_faces, dtype=o3d.core.Dtype.UInt32),
            )
            closed_scenes.append(sc)
            closed_tris += int(mask.sum())
        else:
            open_components += 1

    if closed_scenes:
        return (
            closed_scenes,
            False,
            'per-component hybrid: %d closed (%d tris) signed + %d open thin shell'
            % (len(closed_scenes), closed_tris, open_components),
        )
    return [], False, 'unsigned surface shell; open/nonmanifold mesh'


def bake(work, out, resolution, steps, threads, max_mib, max_atlas, shell,
         field_encoding='8bit-linear', signed_mode='auto'):
    if field_encoding not in ('8bit-linear', '16bit-nearest'):
        raise ValueError('Unsupported field_encoding: ' + str(field_encoding))
    if signed_mode not in ('auto', 'unsigned', 'signed'):
        raise ValueError('Unsupported signed_mode: ' + str(signed_mode))

    start = time.perf_counter()
    mesh, info, textures = load_scene(work)
    bounds = np.asarray(info['model_bounds'])
    pitch = 2.0 / (resolution - 9)
    cells = np.ceil((bounds[1] - bounds[0]) / pitch - 1e-4).astype('i4') + 9
    origin = bounds[0] - 4 * pitch
    nx, ny, nz = map(int, cells)
    columns = math.ceil(math.sqrt(nz * (ny + 2) / (nx + 2)))
    width, height = columns * (nx + 2), math.ceil(nz / columns) * (ny + 2)
    gpu_bytes = width * height * 8
    if max(width, height) > max_atlas or gpu_bytes > max_mib * 1024 ** 2:
        raise ValueError(
            'Atlas budget exceeded: %dx%d, %.2f MiB; select a lower resolution or explicitly raise budget'
            % (width, height, gpu_bytes / 1024 ** 2)
        )

    scene = o3d.t.geometry.RaycastingScene(nthreads=threads)
    scene.add_triangles(
        o3d.core.Tensor(mesh['vertices'], dtype=o3d.core.Dtype.Float32),
        o3d.core.Tensor(mesh['faces'], dtype=o3d.core.Dtype.UInt32),
    )
    sign_evals, watertight, sign_method = build_sign_evaluators(mesh, threads, signed_mode)

    field = np.zeros((height, width, 4), dtype='u1')
    material = np.zeros_like(field)
    x, y = np.meshgrid(np.arange(nx, dtype='f4'), np.arange(ny, dtype='f4'))
    base = np.column_stack([x.ravel(), y.ravel(), np.zeros(nx * ny, dtype='f4')])
    distance_range = max(0.12, 6 * pitch)

    for z in range(nz):
        points = base.copy()
        points[:, 2] = z
        points = (points * pitch + origin).astype('f4')
        query = o3d.core.Tensor(points)
        nearest = scene.compute_closest_points(query, nthreads=threads)
        unsigned = np.linalg.norm(points - nearest['points'].numpy(), axis=1)
        distance = unsigned.copy()
        if sign_evals == 'WHOLE':
            inside = scene.compute_occupancy(query, nthreads=threads, nsamples=3).numpy() > 0.5
            distance[inside] *= -1.0
        elif sign_evals:
            inside = np.zeros(len(points), dtype=bool)
            for sc in sign_evals:
                inside |= (sc.compute_occupancy(query, nthreads=threads, nsamples=3).numpy() > 0.5)
            distance[inside] *= -1.0
        distance = np.minimum(distance, unsigned - shell * pitch)

        layer = np.zeros((nx * ny, 4), dtype='u1')
        norm_dist = np.clip(distance / distance_range, -1.0, 1.0) * 0.5 + 0.5
        if field_encoding == '8bit-linear':
            layer[:, 0] = np.rint(norm_dist * 255.0).clip(0, 255).astype('u1')
            layer[:, 1] = 255
        else:
            code = np.rint(norm_dist * 65535.0).clip(0, 65535).astype('u2')
            layer[:, 0], layer[:, 1] = code >> 8, code & 255

        # Encode nearest-triangle normals for ALL cells (prevents fake (0,0,-1) normal bleed near thin walls).
        all_ids = nearest['primitive_ids'].numpy()
        all_bary = nearest['primitive_uvs'].numpy()
        weights = np.column_stack([1.0 - all_bary.sum(1), all_bary])
        all_normals = unit(np.einsum('ni,nij->nj', weights, mesh['normals'][all_ids]))
        layer[:, 2:] = oct_encode(all_normals)

        colors = np.zeros_like(layer)
        band = np.abs(distance) < 5 * pitch
        if np.any(band):
            color, _ = surface(mesh, info, textures, all_ids[band], all_bary[band])
            colors[band, :3] = np.rint(color * 255.0).clip(0, 255).astype('u1')
        colors[:, 3] = 255

        row, column = divmod(z, columns)
        ys, xs = row * (ny + 2), column * (nx + 2)
        for target, values in ((field, layer), (material, colors)):
            target[ys:ys + ny + 2, xs:xs + nx + 2] = np.pad(
                values.reshape(ny, nx, 4), ((1, 1), (1, 1), (0, 0)), mode='edge'
            )
        if z % 32 == 0 or z == nz - 1:
            print('Baked %d/%d slices' % (z + 1, nz), flush=True)

    assets = Path(out) / 'textures'
    assets.mkdir(parents=True, exist_ok=True)
    Image.fromarray(field).save(assets / 'field.png')
    Image.fromarray(material).save(assets / 'material.png')
    field_channels = (
        'R signed distance uint8 (bilinear-safe), G unused=255, BA octahedral normal'
        if field_encoding == '8bit-linear'
        else 'RG signed distance uint16 (nearest-only), BA octahedral normal'
    )
    metadata = dict(
        schema_version=2,
        field_encoding=field_encoding,
        dimensions=cells.tolist(),
        origin=origin.tolist(),
        pitch=pitch,
        atlas=[width, height],
        tile=[nx + 2, ny + 2],
        columns=columns,
        distance_range=distance_range,
        resolution=resolution,
        steps=steps,
        shell_cells=shell,
        watertight=watertight,
        sign_method=sign_method,
        gpu_bytes_rgba8=gpu_bytes,
        model_bounds=info['model_bounds'],
        bake_seconds=time.perf_counter() - start,
        field_channels=field_channels,
        material_channels='RGB base color, A unused=255',
        assets={p.name: dict(bytes=p.stat().st_size, sha256=digest(p)) for p in assets.glob('*.png')},
    )
    write_json(Path(out) / 'field.json', metadata)
    return metadata
