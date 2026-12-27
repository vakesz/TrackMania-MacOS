/* Draws a fixed set of varied Direct3D 9 shaders and states, each to its own image, and prints
 * a checksum of every image. It has to come out the same with MVK_MAX_MSL_VERSION set and unset
 * (src/shell/tools/probes/smoke-msl-version.sh checks that).
 * Arguments: [cases [seed [file for the raw images]]]. Another seed gives other shaders. */
#define COBJMACROS
#include <windows.h>
#include <d3d9.h>
#include <d3dx9.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SIZE 128
#define GRID 8
#define COUNT(a) (sizeof(a) / sizeof(*(a)))
#define CHECK(call) check((call), #call, __LINE__)

typedef HRESULT (WINAPI *compile_fn)(const char *, UINT, const D3DXMACRO *, ID3DXInclude *, const char *,
                                     const char *, DWORD, ID3DXBuffer **, ID3DXBuffer **, ID3DXConstantTable **);

struct vertex
{
    float position[3], normal[3];
    DWORD color;
    float uv[2];
};

/* The two %f are different in every case, so every case needs a new Metal library. */
static const char *const formulas[] = {
    "pow(abs(r.xyz) + %f, %f)",
    "sin(r.xyz * %f) * cos(r.zyx * %f)",
    "normalize(r.xyz - %f) * %f",
    "exp2(r.xyz * %f) * %f * 0.2",
    "sqrt(abs(r.xyz * %f)) + %f * 0.1",
    "lerp(r.xyz, r.zxy, %f) / (r.w + %f)",
    "saturate(dot(r.xyz, float3(%f, %f, 0.3))).xxx",
    "log2(abs(r.xyz) + %f) * %f",
    "frac(r.xyz * %f) + %f * 0.1",
    "reflect(r.xyz, normalize(r.yzx + %f)) * %f",
    "(r.x > %f * 0.2 ? r.xyz : r.zyx * %f)",
    "ddx(r.xyz) * %f + ddy(r.zxy) * %f + r.xyz",
};

static const char *const vertex_shaders[][2] = {
    /* Fixed-function vertices. */
    {NULL, NULL},
    {"vs_1_1", "o.k = v.k * v.n.z;"},
    {"vs_2_0", "o.p.xy += 0.1 * v.n.xy; o.k = lit(v.n.z, v.k.x, 8.0) * v.k; o.f = 0.3 + 0.5 * v.uv.x;"},
    {"vs_3_0", "for (int i = 0; i < 4; ++i) o.p.x += 0.02 * sin(v.p.y * (i + 1)); o.uv = o.uv.yx * 1.5;"},
};

static compile_fn compile;
static IDirect3DDevice9 *device;

static void check(HRESULT hr, const char *what, int line)
{
    if (SUCCEEDED(hr)) return;
    printf("line %d: %s returned %08lx\n", line, what, hr);
    ExitProcess(1);
}

static const DWORD *build(const char *source, const char *target)
{
    ID3DXBuffer *code = NULL, *errors = NULL;
    if (FAILED(compile(source, strlen(source), NULL, NULL, "main", target, 0, &code, &errors, NULL)))
    {
        printf("%s compile failed: %s\n%s\n", target, errors ? (char *)ID3DXBuffer_GetBufferPointer(errors) : "", source);
        ExitProcess(1);
    }
    return ID3DXBuffer_GetBufferPointer(code);
}

static float next(void)
{
    return rand() / (float)RAND_MAX * 2.0f + 0.1f;
}

static void state(D3DRENDERSTATETYPE name, DWORD value)
{
    CHECK(IDirect3DDevice9_SetRenderState(device, name, value));
}

static void state_float(D3DRENDERSTATETYPE name, float value)
{
    DWORD bits;
    memcpy(&bits, &value, sizeof(bits));
    state(name, bits);
}

/* A bumpy grid in front of the camera, so that normals, depth and colours vary. */
static IDirect3DVertexBuffer9 *create_grid(void)
{
    IDirect3DVertexBuffer9 *buffer;
    struct vertex *v;
    CHECK(IDirect3DDevice9_CreateVertexBuffer(device, GRID * GRID * 6 * sizeof(*v), 0,
            D3DFVF_XYZ | D3DFVF_NORMAL | D3DFVF_DIFFUSE | D3DFVF_TEX1, D3DPOOL_MANAGED, &buffer, NULL));
    CHECK(IDirect3DVertexBuffer9_Lock(buffer, 0, 0, (void **)&v, 0));
    for (int i = 0; i < GRID * GRID * 6; ++i)
    {
        static const int corner[6][2] = {{0, 0}, {1, 0}, {0, 1}, {1, 0}, {1, 1}, {0, 1}};
        int x = i / 6 % GRID + corner[i % 6][0], y = i / 6 / GRID + corner[i % 6][1];
        v[i] = (struct vertex){
            {x * 2.0f / GRID - 1.0f, y * 2.0f / GRID - 1.0f, 0.5f + (x * y % 3) * 0.2f},
            {(x % 3 - 1) * 0.5f, (y % 3 - 1) * 0.5f, 0.7f},
            D3DCOLOR_ARGB(40 + x * 25, 255 - x * 20, 60 + y * 20, 90 + (x + y) * 10),
            {x / (float)GRID, y / (float)GRID}};
    }
    CHECK(IDirect3DVertexBuffer9_Unlock(buffer));
    return buffer;
}

static void fill(D3DLOCKED_BOX box, int depth, int seed)
{
    for (int z = 0; z < depth; ++z)
        for (int y = 0; y < 32; ++y)
            for (int x = 0; x < 32; ++x)
                ((DWORD *)((char *)box.pBits + z * box.SlicePitch + y * box.RowPitch))[x] =
                    (DWORD)(x * 7919 + y * 104729 + z * 611953 + seed) * 2654435761u;
}

/* A 2D, a cube and a volume texture, in the order of samplers[] below. */
static void create_textures(IDirect3DBaseTexture9 *textures[3])
{
    IDirect3DTexture9 *flat;
    IDirect3DCubeTexture9 *cube;
    IDirect3DVolumeTexture9 *volume;
    D3DLOCKED_RECT rect;
    D3DLOCKED_BOX box;
    CHECK(IDirect3DDevice9_CreateTexture(device, 32, 32, 1, 0, D3DFMT_A8R8G8B8, D3DPOOL_MANAGED, &flat, NULL));
    CHECK(IDirect3DTexture9_LockRect(flat, 0, &rect, NULL, 0));
    fill((D3DLOCKED_BOX){rect.Pitch, 0, rect.pBits}, 1, 1);
    CHECK(IDirect3DTexture9_UnlockRect(flat, 0));
    CHECK(IDirect3DDevice9_CreateCubeTexture(device, 32, 1, 0, D3DFMT_A8R8G8B8, D3DPOOL_MANAGED, &cube, NULL));
    for (int face = 0; face < 6; ++face)
    {
        CHECK(IDirect3DCubeTexture9_LockRect(cube, face, 0, &rect, NULL, 0));
        fill((D3DLOCKED_BOX){rect.Pitch, 0, rect.pBits}, 1, face + 2);
        CHECK(IDirect3DCubeTexture9_UnlockRect(cube, face, 0));
    }
    CHECK(IDirect3DDevice9_CreateVolumeTexture(device, 32, 32, 8, 1, 0, D3DFMT_A8R8G8B8, D3DPOOL_MANAGED, &volume, NULL));
    CHECK(IDirect3DVolumeTexture9_LockBox(volume, 0, &box, NULL, 0));
    fill(box, 8, 8);
    CHECK(IDirect3DVolumeTexture9_UnlockBox(volume, 0));
    textures[0] = (IDirect3DBaseTexture9 *)flat;
    textures[1] = (IDirect3DBaseTexture9 *)cube;
    textures[2] = (IDirect3DBaseTexture9 *)volume;
}

static void set_fixed_function(int i)
{
    static const D3DTEXTUREOP ops[] = {D3DTOP_MODULATE, D3DTOP_ADDSIGNED, D3DTOP_MODULATE2X, D3DTOP_DOTPRODUCT3,
                                       D3DTOP_SUBTRACT, D3DTOP_BLENDDIFFUSEALPHA};
    D3DLIGHT9 light = {.Type = D3DLIGHT_POINT, .Diffuse = {1, 0.8f, next(), 1}, .Specular = {1, 1, 1, 1},
                       .Position = {0.3f, 0.2f, -1}, .Range = 10, .Attenuation0 = 0.5f, .Attenuation1 = 0.4f};
    D3DMATERIAL9 material = {.Diffuse = {1, 1, 1, 1}, .Specular = {1, 1, 1, 1}, .Power = 12};
    CHECK(IDirect3DDevice9_SetTextureStageState(device, 0, D3DTSS_COLOROP, ops[i % COUNT(ops)]));
    CHECK(IDirect3DDevice9_SetTextureStageState(device, 0, D3DTSS_ALPHAOP, i & 1 ? D3DTOP_MODULATE : D3DTOP_SELECTARG2));
    CHECK(IDirect3DDevice9_SetTextureStageState(device, 0, D3DTSS_TEXCOORDINDEX,
            i % 5 == 4 ? D3DTSS_TCI_CAMERASPACENORMAL : D3DTSS_TCI_PASSTHRU));
    CHECK(IDirect3DDevice9_SetLight(device, 0, &light));
    CHECK(IDirect3DDevice9_LightEnable(device, 0, TRUE));
    CHECK(IDirect3DDevice9_SetMaterial(device, &material));
    state(D3DRS_LIGHTING, i / 2 % 2);
    state(D3DRS_SPECULARENABLE, i / 2 % 2);
}

/* Fog, alpha test, blending and sRGB each run at their own period, so the cases mix them. */
static void set_states(int i)
{
    state(D3DRS_FOGENABLE, i % 3 == 1);
    state(D3DRS_FOGCOLOR, 0x4080c0);
    state(D3DRS_FOGVERTEXMODE, i % 2 ? D3DFOG_NONE : D3DFOG_LINEAR);
    state(D3DRS_FOGTABLEMODE, i % 2 ? (i / 6 % 2 ? D3DFOG_LINEAR : D3DFOG_EXP2) : D3DFOG_NONE);
    state_float(D3DRS_FOGSTART, 0.2f);
    state_float(D3DRS_FOGEND, 1.5f);
    state_float(D3DRS_FOGDENSITY, 0.7f);
    state(D3DRS_ALPHATESTENABLE, i % 4 == 2);
    state(D3DRS_ALPHAFUNC, i / 4 % 2 ? D3DCMP_GREATEREQUAL : D3DCMP_LESS);
    state(D3DRS_ALPHAREF, 120);
    state(D3DRS_ALPHABLENDENABLE, i % 5 == 3);
    state(D3DRS_SRCBLEND, i / 5 % 2 ? D3DBLEND_SRCALPHA : D3DBLEND_ONE);
    state(D3DRS_DESTBLEND, D3DBLEND_INVSRCALPHA);
    state(D3DRS_SRGBWRITEENABLE, i % 7 == 2);
    state(D3DRS_SHADEMODE, i % 11 == 5 ? D3DSHADE_FLAT : D3DSHADE_GOURAUD);
    state(D3DRS_CULLMODE, D3DCULL_NONE);
    CHECK(IDirect3DDevice9_SetSamplerState(device, 0, D3DSAMP_SRGBTEXTURE, i % 7 == 4));
    CHECK(IDirect3DDevice9_SetSamplerState(device, 0, D3DSAMP_MAGFILTER, i % 9 == 0 ? D3DTEXF_POINT : D3DTEXF_LINEAR));
    CHECK(IDirect3DDevice9_SetSamplerState(device, 0, D3DSAMP_ADDRESSU, i % 8 == 7 ? D3DTADDRESS_BORDER : D3DTADDRESS_WRAP));
    CHECK(IDirect3DDevice9_SetSamplerState(device, 0, D3DSAMP_BORDERCOLOR, 0xffffff00));
}

static void set_shaders(int i, IDirect3DBaseTexture9 *const textures[3])
{
    static const char *const samplers[] = {"tex2D(s, v.uv * 1.3)", "texCUBE(s, v.n + 0.1)",
                                           "tex3D(s, float3(v.uv, v.k.x))"};
    char formula[256], source[1024];
    IDirect3DVertexShader9 *vs = NULL;
    IDirect3DPixelShader9 *ps = NULL;
    const char *const *vertex = vertex_shaders[i % COUNT(vertex_shaders)];
    const char *body = formulas[i / 4 % COUNT(formulas)];
    /* Wine compiles sin only for shader model 3. D9VK takes that with any vertex shader. */
    const char *target = (vertex[0] && !strcmp(vertex[0], "vs_3_0")) || strstr(body, "sin(") ? "ps_3_0" : "ps_2_b";
    int kind = i % 16 < 12 ? i / 4 % 3 : 0;
    float a = next(), b = next();

    if (vertex[0])
    {
        snprintf(source, sizeof(source),
                "float4x4 m : register(c0);\n"
                "struct V { float4 p : POSITION; float3 n : NORMAL; float4 k : COLOR0; float2 uv : TEXCOORD0; };\n"
                "struct O { float4 p : POSITION; float4 k : COLOR0; float2 uv : TEXCOORD0; float3 n : TEXCOORD1;%s };\n"
                "O main(V v) { O o; o.p = mul(v.p, m) + %f * 0.01; o.k = v.k; o.uv = v.uv; o.n = v.n;%s %s return o; }\n",
                strcmp(vertex[0], "vs_3_0") ? " float f : FOG;" : "", a,
                strcmp(vertex[0], "vs_3_0") ? " o.f = 0.6;" : "", vertex[1]);
        CHECK(IDirect3DDevice9_CreateVertexShader(device, build(source, vertex[0]), &vs));
    }
    /* Every fourth set of four cases also goes without a pixel shader. */
    if (i / 4 % 4 != 3 || (vertex[0] && !strcmp(vertex[0], "vs_3_0")))
    {
        snprintf(formula, sizeof(formula), body, a, b);
        snprintf(source, sizeof(source),
                "sampler s;\n"
                "struct V { float4 k : COLOR0; float2 uv : TEXCOORD0;%s };\n"
                "float4 main(V v) : COLOR { %s float4 r = %s * v.k + 0.01; r.xyz = %s; return r; }\n",
                vertex[0] ? " float3 n : TEXCOORD1;" : "", vertex[0] ? "" : "float3 n = float3(v.uv, 0.5);",
                samplers[kind], formula);
        if (!vertex[0])
        {
            char *n = strstr(source, "v.n +");
            if (n) memcpy(n, "  n +", 5);
        }
        CHECK(IDirect3DDevice9_CreatePixelShader(device, build(source, target), &ps));
    }
    CHECK(IDirect3DDevice9_SetTexture(device, 0, textures[ps ? kind : 0]));
    CHECK(IDirect3DDevice9_SetVertexShader(device, vs));
    CHECK(IDirect3DDevice9_SetPixelShader(device, ps));
}

int main(int argc, char **argv)
{
    static const D3DFORMAT formats[2] = {D3DFMT_A8R8G8B8, D3DFMT_A16B16G16R16F};
    static const int pixel_size[2] = {4, 8};
    int cases = argc > 1 ? atoi(argv[1]) : 128, empty = 0;
    FILE *raw = argc > 3 ? fopen(argv[3], "wb") : NULL;
    /* Row vectors: looks down +z, with w growing with z for perspective. */
    D3DMATRIX projection = {{{1.1f, 0, 0, 0, 0, 1.1f, 0, 0, 0, 0, 0.8f, 0.6f, 0, 0, 0, 0.7f}}}, columns;
    IDirect3DSurface9 *targets[2], *copies[2];
    IDirect3DBaseTexture9 *textures[3];
    IDirect3DVertexBuffer9 *grid;
    D3DPRESENT_PARAMETERS pp = {.BackBufferWidth = SIZE, .BackBufferHeight = SIZE, .BackBufferFormat = D3DFMT_X8R8G8B8,
                                .SwapEffect = D3DSWAPEFFECT_DISCARD, .Windowed = TRUE, .EnableAutoDepthStencil = TRUE,
                                .AutoDepthStencilFormat = D3DFMT_D24S8};
    IDirect3D9 *d3d = Direct3DCreate9(D3D_SDK_VERSION);
    HMODULE d3dx = LoadLibraryA("d3dx9_43.dll");

    srand(argc > 2 ? atoi(argv[2]) : 1);
    compile = d3dx ? (compile_fn)(void *)GetProcAddress(d3dx, "D3DXCompileShader") : NULL;
    pp.hDeviceWindow = CreateWindowA("static", "shader draw", WS_OVERLAPPEDWINDOW, 0, 0, SIZE, SIZE, NULL, NULL, NULL, NULL);
    if (!d3d || !compile || !pp.hDeviceWindow)
    {
        printf("d3d9, d3dx9_43 or a window is missing\n");
        return 1;
    }
    CHECK(IDirect3D9_CreateDevice(d3d, 0, D3DDEVTYPE_HAL, pp.hDeviceWindow, D3DCREATE_HARDWARE_VERTEXPROCESSING, &pp, &device));
    for (int k = 0; k < 2; ++k)
    {
        CHECK(IDirect3DDevice9_CreateRenderTarget(device, SIZE, SIZE, formats[k], D3DMULTISAMPLE_NONE, 0, FALSE, &targets[k], NULL));
        CHECK(IDirect3DDevice9_CreateOffscreenPlainSurface(device, SIZE, SIZE, formats[k], D3DPOOL_SYSTEMMEM, &copies[k], NULL));
    }
    create_textures(textures);
    grid = create_grid();
    for (int k = 0; k < 16; ++k) columns.m[k % 4][k / 4] = projection.m[k / 4][k % 4];
    CHECK(IDirect3DDevice9_SetTransform(device, D3DTS_PROJECTION, &projection));
    CHECK(IDirect3DDevice9_SetVertexShaderConstantF(device, 0, &columns.m[0][0], 4));
    CHECK(IDirect3DDevice9_SetFVF(device, D3DFVF_XYZ | D3DFVF_NORMAL | D3DFVF_DIFFUSE | D3DFVF_TEX1));
    CHECK(IDirect3DDevice9_SetStreamSource(device, 0, grid, 0, sizeof(struct vertex)));

    for (int i = 0; i < cases; ++i)
    {
        /* sRGB writes need an 8-bit target; the float one shows every bit of the arithmetic. */
        int wide = i % 7 != 2 && i / 2 % 2, covered = 0;
        unsigned long long hash = 14695981039346656037ull;
        D3DLOCKED_RECT rect;
        CHECK(IDirect3DDevice9_SetRenderTarget(device, 0, targets[wide]));
        CHECK(IDirect3DDevice9_Clear(device, 0, NULL, D3DCLEAR_TARGET | D3DCLEAR_ZBUFFER | D3DCLEAR_STENCIL, 0, 1.0f, 0));
        set_fixed_function(i);
        set_states(i);
        set_shaders(i, textures);
        CHECK(IDirect3DDevice9_BeginScene(device));
        CHECK(IDirect3DDevice9_DrawPrimitive(device, D3DPT_TRIANGLELIST, 0, GRID * GRID * 2));
        CHECK(IDirect3DDevice9_EndScene(device));
        CHECK(IDirect3DDevice9_GetRenderTargetData(device, targets[wide], copies[wide]));
        CHECK(IDirect3DSurface9_LockRect(copies[wide], &rect, NULL, D3DLOCK_READONLY));
        for (int y = 0; y < SIZE; ++y)
        {
            const BYTE *row = (const BYTE *)rect.pBits + y * rect.Pitch;
            for (int x = 0; x < SIZE * pixel_size[wide]; ++x)
            {
                hash = (hash ^ row[x]) * 1099511628211ull;
                covered += row[x] != 0;
            }
            if (raw) fwrite(row, pixel_size[wide], SIZE, raw);
        }
        CHECK(IDirect3DSurface9_UnlockRect(copies[wide]));
        printf("case %d %s %016llx %d\n", i, wide ? "float" : "8-bit", hash, covered);
        empty += !covered;
    }
    if (raw) fclose(raw);
    printf("%d cases, %d empty\n", cases, empty);
    return empty != 0;
}
