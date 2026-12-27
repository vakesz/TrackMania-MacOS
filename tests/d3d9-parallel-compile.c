/* Draws pixel shaders that have never been compiled in one frame and reports how long it took.
 *
 *   d3d9-parallel-compile SHADERS SEED [release]
 *
 * SEED makes the shaders new to Metal's cache as well; repeat a seed for a warm run.
 *
 * Each shader fills one cell with its own known colour. The program prints the time of the first
 * frame that uses them and a hash of its image, and returns 1 if any cell of it is missing or has a
 * wrong colour. With "release" it lets go of the device right after the draws, while the shaders
 * may still be compiling, and only has to end without a crash. */
#define COBJMACROS
#include <windows.h>
#include <d3d9.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define WIDTH 320
#define HEIGHT 240
#define CELL 16
#define MAX_SHADERS ((WIDTH / CELL) * (HEIGHT / CELL))
#define WARMUP_FRAMES 60

struct vertex
{
    float x, y, z, w;
    DWORD color;
};

static IDirect3DDevice9 *device;
static IDirect3DPixelShader9 *shaders[MAX_SHADERS];
static DWORD colors[MAX_SHADERS];

static double now_ms(void)
{
    LARGE_INTEGER counter, frequency;
    QueryPerformanceCounter(&counter);
    QueryPerformanceFrequency(&frequency);
    return counter.QuadPart * 1000.0 / frequency.QuadPart;
}

static void check(HRESULT hr, const char *what)
{
    if (FAILED(hr))
    {
        printf("FAIL %s hr=%08lx\n", what, (unsigned long)hr);
        exit(1);
    }
}

static DWORD float_bits(float value)
{
    DWORD bits;
    memcpy(&bits, &value, sizeof(bits));
    return bits;
}

/* ps_2_0: r0 = c0, 47 steps of r0 = r0 * c0 + c0 to give the compiler work, then r0 * 0 + colour. c0
 * holds the seed, so the code is new for each shader. */
static void create_shader(unsigned int index, unsigned int seed)
{
    DWORD code[1 + 3 * 6 + 49 * 5 + 3 + 1], *p = code;
    unsigned int red = 1 + index % 255, green = 255 - index / 2, blue = 40 + index % 200;
    float unique = 0.25f + (seed % 100000) / 262144.0f;
    const float constants[3][4] = {
        {unique, 0.25f + index / 1024.0f, 0.5f, 0.125f},
        {0.0f, 0.0f, 0.0f, 0.0f},
        {red / 255.0f, green / 255.0f, blue / 255.0f, 1.0f},
    };

    *p++ = D3DPS_VERSION(2, 0);
    for (unsigned int i = 0; i < 3; i++)
    {
        *p++ = D3DSIO_DEF | (5 << D3DSI_INSTLENGTH_SHIFT);
        *p++ = 0xa00f0000 | i; /* c<i> */
        for (unsigned int j = 0; j < 4; j++)
            *p++ = float_bits(constants[i][j]);
    }
    *p++ = D3DSIO_MOV | (2 << D3DSI_INSTLENGTH_SHIFT);
    *p++ = 0x800f0000; /* r0 */
    *p++ = 0xa0e40000; /* c0 */
    for (unsigned int i = 0; i < 48; i++)
    {
        *p++ = D3DSIO_MAD | (4 << D3DSI_INSTLENGTH_SHIFT);
        *p++ = 0x800f0000;                               /* r0 */
        *p++ = 0x80e40000;                               /* r0 */
        *p++ = i == 47 ? 0xa0e40001 : 0xa0e40000; /* c1 at the end, else c0 */
        *p++ = i == 47 ? 0xa0e40002 : 0xa0e40000; /* c2 at the end, else c0 */
    }
    *p++ = D3DSIO_MOV | (2 << D3DSI_INSTLENGTH_SHIFT);
    *p++ = 0x800f0800; /* oC0 */
    *p++ = 0x80e40000; /* r0 */
    *p++ = D3DPS_END();

    colors[index] = red << 16 | green << 8 | blue;
    check(IDirect3DDevice9_CreatePixelShader(device, code, &shaders[index]), "CreatePixelShader");
}

static void draw_cell(unsigned int index)
{
    float left = index % (WIDTH / CELL) * CELL - 0.5f, top = index / (WIDTH / CELL) * CELL - 0.5f;
    const struct vertex quad[4] = {
        {left, top, 0.5f, 1.0f, 0xffffffff},
        {left + CELL, top, 0.5f, 1.0f, 0xffffffff},
        {left, top + CELL, 0.5f, 1.0f, 0xffffffff},
        {left + CELL, top + CELL, 0.5f, 1.0f, 0xffffffff},
    };
    IDirect3DDevice9_DrawPrimitiveUP(device, D3DPT_TRIANGLESTRIP, 2, quad, sizeof(quad[0]));
}

/* Exits if a cell does not have the colour of its shader. */
static unsigned long long read_cells(IDirect3DSurface9 *source, IDirect3DSurface9 *copy, unsigned int count)
{
    unsigned long long hash = 14695981039346656037ull;
    D3DLOCKED_RECT rect;

    check(IDirect3DDevice9_GetRenderTargetData(device, source, copy), "GetRenderTargetData");
    check(IDirect3DSurface9_LockRect(copy, &rect, NULL, D3DLOCK_READONLY), "LockRect");
    for (unsigned int y = 0; y < HEIGHT; y++)
        for (unsigned int x = 0; x < WIDTH; x++)
        {
            DWORD pixel = ((DWORD *)((char *)rect.pBits + y * rect.Pitch))[x] & 0xffffff;
            unsigned int index = y / CELL * (WIDTH / CELL) + x / CELL;
            DWORD expected = index < count ? colors[index] : 0;

            hash = (hash ^ pixel) * 1099511628211ull;
            if (pixel != expected)
            {
                printf("FAIL cell %u is %06lx, expected %06lx\n", index, pixel, expected);
                exit(1);
            }
        }
    IDirect3DSurface9_UnlockRect(copy);
    return hash;
}

int main(int argc, char **argv)
{
    unsigned int count = argc > 1 ? atoi(argv[1]) : 40, seed = argc > 2 ? atoi(argv[2]) : 1;
    BOOL release = argc > 3 && !strcmp(argv[3], "release");
    D3DPRESENT_PARAMETERS params = {0};
    IDirect3DSurface9 *copy, *back;
    WNDCLASSA window_class = {0};
    unsigned long long hash = 0;
    double begin = 0;
    IDirect3D9 *d3d;
    HWND window;

    if (!count || count > MAX_SHADERS)
        return printf("FAIL shader count\n"), 1;
    window_class.lpfnWndProc = DefWindowProcA;
    window_class.lpszClassName = "d3d9-parallel-compile";
    RegisterClassA(&window_class);
    window = CreateWindowA("d3d9-parallel-compile", "d3d9-parallel-compile", WS_OVERLAPPEDWINDOW, 50,
            50, WIDTH + 16, HEIGHT + 38, 0, 0, 0, 0);
    ShowWindow(window, SW_SHOWNOACTIVATE);

    if (!(d3d = Direct3DCreate9(D3D_SDK_VERSION)))
        return printf("FAIL Direct3DCreate9\n"), 1;
    params.BackBufferWidth = WIDTH;
    params.BackBufferHeight = HEIGHT;
    params.BackBufferFormat = D3DFMT_X8R8G8B8;
    params.SwapEffect = D3DSWAPEFFECT_DISCARD;
    params.hDeviceWindow = window;
    params.Windowed = TRUE;
    params.PresentationInterval = D3DPRESENT_INTERVAL_IMMEDIATE;
    check(IDirect3D9_CreateDevice(d3d, 0, D3DDEVTYPE_HAL, window,
            D3DCREATE_HARDWARE_VERTEXPROCESSING, &params, &device), "CreateDevice");
    check(IDirect3DDevice9_CreateOffscreenPlainSurface(device, WIDTH, HEIGHT, D3DFMT_X8R8G8B8,
            D3DPOOL_SYSTEMMEM, &copy, NULL), "CreateOffscreenPlainSurface");
    for (unsigned int i = 0; i < count; i++)
        create_shader(i, seed);
    IDirect3DDevice9_SetFVF(device, D3DFVF_XYZRHW | D3DFVF_DIFFUSE);
    IDirect3DDevice9_SetRenderState(device, D3DRS_ZENABLE, FALSE);

    /* Warm up with fixed-function draws. The last frame uses the new shaders. */
    for (unsigned int frame = 0; frame <= WARMUP_FRAMES; frame++)
    {
        BOOL last = frame == WARMUP_FRAMES;

        begin = now_ms();
        check(IDirect3DDevice9_GetBackBuffer(device, 0, 0, D3DBACKBUFFER_TYPE_MONO, &back),
                "GetBackBuffer");
        IDirect3DDevice9_Clear(device, 0, NULL, D3DCLEAR_TARGET, 0, 1.0f, 0);
        IDirect3DDevice9_BeginScene(device);
        for (unsigned int i = 0; i < count; i++)
        {
            IDirect3DDevice9_SetPixelShader(device, last ? shaders[i] : NULL);
            draw_cell(i);
        }
        IDirect3DDevice9_EndScene(device);
        if (last && !release)
            hash = read_cells(back, copy, count);
        IDirect3DDevice9_Present(device, NULL, NULL, NULL, NULL);
        IDirect3DSurface9_Release(back);
    }
    if (release)
    {
        IDirect3DDevice9_SetPixelShader(device, NULL);
        for (unsigned int i = 0; i < count; i++)
            IDirect3DPixelShader9_Release(shaders[i]);
        IDirect3DSurface9_Release(copy);
        if (IDirect3DDevice9_Release(device))
            return printf("FAIL the device is still in use\n"), 1;
        IDirect3D9_Release(d3d);
        return printf("released\n"), 0;
    }
    printf("%u shaders, first frame %.0f ms, image %016llx\n", count, now_ms() - begin, hash);
    return 0;
}
