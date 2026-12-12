"""Generate reusable model-space functions and an MC fullscreen adapter."""
from pathlib import Path
import re
from common import write_json, digest


def vector(v):
    return 'vec%d(%s)' % (len(v), ','.join('%.12f' % float(x) for x in v))


def distance_function(prefix, uprefix, encoding):
    if encoding == '8bit-linear':
        # Single-channel R signed distance: monotonic under hardware bilinear filtering (no 256-carry artifact).
        return (
            'float %sDistance(vec3 p){\n'
            '    return (%sSample(TEXTURE_3,p).r*2.0-1.0)*%s_RANGE;\n'
            '}' % (prefix, prefix, uprefix)
        )
    if encoding == '16bit-nearest':
        # Two-channel RG uint16 distance: requires NEAREST filtering and manual 8-corner trilinear unpack.
        return (
            'float %sDistanceCell(vec3 cell){\n'
            '    return (dot(texture2D(TEXTURE_3,%sAtlas(cell)).rg,vec2(65280.0,255.0))/65535.0*2.0-1.0)*%s_RANGE;\n'
            '}\n'
            'float %sDistance(vec3 p){\n'
            '    vec3 cell=clamp((p-%s_ORIGIN)/%s_PITCH,vec3(0.0),%s_GRID-1.0),a=floor(cell),f=fract(cell);\n'
            '    float d0=mix(mix(%sDistanceCell(a),%sDistanceCell(a+vec3(1.0,0.0,0.0)),f.x),\n'
            '                 mix(%sDistanceCell(a+vec3(0.0,1.0,0.0)),%sDistanceCell(a+vec3(1.0,1.0,0.0)),f.x),f.y);\n'
            '    float d1=mix(mix(%sDistanceCell(a+vec3(0.0,0.0,1.0)),%sDistanceCell(a+vec3(1.0,0.0,1.0)),f.x),\n'
            '                 mix(%sDistanceCell(a+vec3(0.0,1.0,1.0)),%sDistanceCell(a+vec3(1.0,1.0,1.0)),f.x),f.y);\n'
            '    return mix(d0,d1,f.z);\n'
            '}' % (
                prefix, prefix, uprefix,
                prefix, uprefix, uprefix, uprefix,
                prefix, prefix, prefix, prefix,
                prefix, prefix, prefix, prefix,
            )
        )
    raise ValueError('Unsupported field_encoding: ' + str(encoding))


def generate(out, meta, name, prefix='ms'):
    if not re.fullmatch(r'[a-z][a-z0-9_]*', prefix):
        raise ValueError('--prefix must be lowercase ASCII identifier starting with a letter')
    uprefix = prefix.upper()
    encoding = meta.get('field_encoding', '8bit-linear')
    field_filter = 'Nearest' if encoding == '16bit-nearest' else 'Bilinear'

    out = Path(out)
    code = (Path(__file__).parent / 'model.glsl.in').read_text(encoding='utf-8')
    values = dict(
        GRID=vector(meta['dimensions']),
        ORIGIN=vector(meta['origin']),
        PITCH='%.12f' % float(meta['pitch']),
        ATLAS=vector(meta['atlas']),
        TILE=vector(meta['tile']),
        COLUMNS='%.1f' % float(meta['columns']),
        RANGE='%.12f' % float(meta['distance_range']),
        STEPS=str(int(meta['steps'])),
        PREFIX=prefix,
        UPREFIX=uprefix,
        DISTANCE_FN=distance_function(prefix, uprefix, encoding),
    )
    for key, value in values.items():
        code = code.replace('@' + key + '@', value)
    if '@' in code:
        raise ValueError('Unresolved model template token')
    (out / 'model.glsl').write_text(code, encoding='utf-8')

    center = float(meta['model_bounds'][1][1]) * 0.5
    header = '''// __multiversion__
#include "fragmentVersionCentroidUV.h"
#ifndef LAYOUT_BINDING
#define LAYOUT_BINDING(x)
#endif
#ifdef GL_ES
precision highp float;
precision highp int;
#endif
LAYOUT_BINDING(3) uniform sampler2D TEXTURE_3;
LAYOUT_BINDING(4) uniform sampler2D TEXTURE_4;
uniform vec4 EXTRA_VECTOR1; // seconds,width,height,degreesPerSecond
'''
    main = '''
void main(){
    float aspect=EXTRA_VECTOR1.y/max(EXTRA_VECTOR1.z,1.0);
    vec3 target=vec3(0.0,@CENTER@,0.0);
    vec3 origin=target+vec3(2.4,1.5,3.0)*max(1.0,1.1/aspect);
    vec3 forward=normalize(target-origin),right=normalize(cross(forward,vec3(0.0,1.0,0.0)));
    vec3 up=cross(right,forward);
    vec2 screen=uv*2.0-1.0;
    vec3 direction=normalize(forward+0.31529879*(right*screen.x*aspect+up*screen.y));
    float angle=radians(mod(EXTRA_VECTOR1.x*EXTRA_VECTOR1.w,360.0));
    vec2 spin=vec2(cos(angle),sin(angle));
    vec3 ro=@PREFIX@Spin(origin,vec2(spin.x,-spin.y)),rd=@PREFIX@Spin(direction,vec2(spin.x,-spin.y));
    vec3 color=mix(vec3(0.018,0.025,0.042),vec3(0.065,0.085,0.12),uv.y);
#ifdef MODEL_VALIDATE_MASK
    color=vec3(0.0);
#endif
    float travel;
    if(@PREFIX@Trace(ro,rd,1000000.0,travel)){
#ifdef MODEL_VALIDATE_MASK
        color=vec3(1.0);
#else
        vec3 point=ro+rd*travel;
        color=@PREFIX@Shade(@PREFIX@Sample(TEXTURE_4,point).rgb,normalize(@PREFIX@Spin(@PREFIX@Normal(point),spin)),direction);
#endif
    }
    gl_FragColor=vec4(color,1.0);
}
'''.replace('@CENTER@', '%.12f' % center).replace('@PREFIX@', prefix)

    (out / (name + '.fragment')).write_text(header + code + main, encoding='utf-8')
    (out / (name + '.vertex')).write_text('''// __multiversion__
#include "vertexVersionCentroidUV.h"
#include "uniformWorldConstants.h"
attribute POS4 POSITION;
attribute vec2 TEXCOORD_0;
void main(){gl_Position=vec4(POSITION.xyz,1.0);uv=TEXCOORD_0;}
''', encoding='utf-8')

    write_json(out / 'integration.json', dict(
        name=name,
        prefix=prefix,
        field_encoding=encoding,
        fragment=name + '.fragment',
        vertex=name + '.vertex',
        params=[dict(name='P0', uniform='EXTRA_VECTOR1', value=[0, 1920, 1080, 20],
                     meaning=['seconds', 'width', 'height', 'degreesPerSecond'])],
        depth_enable=True,
        texture_bindings=[
            dict(file='textures/field.png', sampler='TEXTURE_3', slot=3,
                 filter=field_filter, wrap='Clamp', mipmaps=False, srgb=False),
            dict(file='textures/material.png', sampler='TEXTURE_4', slot=4,
                 filter='Bilinear', wrap='Clamp', mipmaps=False, srgb=False),
        ],
        texture_filter=field_filter,
        texture_wrap='Clamp',
        mipmaps=False,
        model_space='Y up; longest edge=2; bottom y=0',
        model_functions=dict(
            trace='%sTrace(localOrigin,localUnitDirection,maxDistance,outTravel)' % prefix,
            normal='%sNormal(localPoint)' % prefix,
            color='%sSample(TEXTURE_4,localPoint).rgb' % prefix,
        ),
        source_sha256=digest(out / (name + '.fragment')),
        deployment='Merge into project-specific static pass/material and lifecycle after verifying its texture/matrix contract',
    ))
