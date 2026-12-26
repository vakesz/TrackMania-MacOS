/* Draws pixel shaders that have never been compiled and reports how long the frames stall and
 * when every shader is on screen. Run it with dxvk.enableAsync on and an empty state cache.
 *
 *   d3d9-async-compile TARGET SHADERS SEED [wait|skip]
 *
 * TARGET says where a frame draws:
 *   bb1, bb2, bb3   the back buffer, with that many of them; nothing else is a render target
 *   off             one offscreen target, copied to the back buffer (never rebound)
 *   both            an offscreen target, then the back buffer
 *   once            a new offscreen target for the new shaders, drawn a single time: nothing may
 *                   be missing from it, so its frame has to wait
 *   keep            one back buffer that keeps its contents: cleared in every frame until the new
 *                   shaders are drawn over it without a clear, so that frame has to wait
 *   never           the same, but never cleared
 * SEED makes the shaders new to Metal's own cache as well; repeat a seed for a warm run.
 *
 * Each shader fills one cell with its own known colour. The program prints the worst frame, the
 * number of frames until no cell is missing and a hash of the last image. It returns 1 if a cell
 * holds anything but its colour or the clear colour, if a cell is still missing after a minute or
 * from the single "once" frame, or if the first frame did not do what the last argument says:
 * wait for its shaders, or skip the draws that need them. */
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

/* Returns the number of cells not drawn yet and exits on a wrong colour. */
static unsigned int read_cells(IDirect3DSurface9 *source, IDirect3DSurface9 *copy,
        unsigned int count, unsigned long long *hash)
{
    unsigned int missing = 0;
    D3DLOCKED_RECT rect;

    check(IDirect3DDevice9_GetRenderTargetData(device, source, copy), "GetRenderTargetData");
    check(IDirect3DSurface9_LockRect(copy, &rect, NULL, D3DLOCK_READONLY), "LockRect");
    *hash = 14695981039346656037ull;
    for (unsigned int y = 0; y < HEIGHT; y++)
        for (unsigned int x = 0; x < WIDTH; x++)
        {
            DWORD pixel = ((DWORD *)((char *)rect.pBits + y * rect.Pitch))[x] & 0xffffff;
            unsigned int index = y / CELL * (WIDTH / CELL) + x / CELL;

            *hash = (*hash ^ pixel) * 1099511628211ull;
            if (pixel != (index < count ? colors[index] : 0) && pixel)
            {
                printf("FAIL cell %u is %06lx, expected %06lx\n", index, pixel,
                        index < count ? colors[index] : 0);
                exit(1);
            }
            if (index < count && !pixel && x % CELL == 0 && y % CELL == 0)
                missing++;
        }
    IDirect3DSurface9_UnlockRect(copy);
    return missing;
}

int main(int argc, char **argv)
{
    const char *target = argc > 1 ? argv[1] : "bb2";
    unsigned int count = argc > 2 ? atoi(argv[2]) : 20, seed = argc > 3 ? atoi(argv[3]) : 1;
    const char *expected = argc > 4 ? argv[4] : "";
    double worst = 0, start = 0;
    unsigned int back_buffers = !strncmp(target, "bb", 2) ? atoi(target + 2) : 1;
    BOOL both = !strcmp(target, "both"), once = !strcmp(target, "once");
    BOOL never = !strcmp(target, "never"), keep = never || !strcmp(target, "keep");
    BOOL offscreen = both || once || !strcmp(target, "off");
    IDirect3DSurface9 *surface = NULL, *once_surface = NULL, *copy, *back;
    unsigned int missing = count, frame = 0;
    unsigned long long hash = 0;
    D3DPRESENT_PARAMETERS params = {0};
    WNDCLASSA window_class = {0};
    IDirect3D9 *d3d;
    HWND window;

    if (!count || count > MAX_SHADERS)
        return printf("FAIL shader count\n"), 1;
    window_class.lpfnWndProc = DefWindowProcA;
    window_class.lpszClassName = "d3d9-async-compile";
    RegisterClassA(&window_class);
    window = CreateWindowA("d3d9-async-compile", "d3d9-async-compile", WS_OVERLAPPEDWINDOW, 50, 50,
            WIDTH + 16, HEIGHT + 38, 0, 0, 0, 0);
    ShowWindow(window, SW_SHOWNOACTIVATE);

    if (!(d3d = Direct3DCreate9(D3D_SDK_VERSION)))
        return printf("FAIL Direct3DCreate9\n"), 1;
    params.BackBufferWidth = WIDTH;
    params.BackBufferHeight = HEIGHT;
    params.BackBufferFormat = D3DFMT_X8R8G8B8;
    params.BackBufferCount = back_buffers;
    params.SwapEffect = keep ? D3DSWAPEFFECT_COPY : D3DSWAPEFFECT_DISCARD;
    params.hDeviceWindow = window;
    params.Windowed = TRUE;
    params.EnableAutoDepthStencil = TRUE;
    params.AutoDepthStencilFormat = D3DFMT_D24S8;
    params.PresentationInterval = D3DPRESENT_INTERVAL_IMMEDIATE;
    check(IDirect3D9_CreateDevice(d3d, 0, D3DDEVTYPE_HAL, window,
            D3DCREATE_HARDWARE_VERTEXPROCESSING, &params, &device), "CreateDevice");
    check(IDirect3DDevice9_CreateOffscreenPlainSurface(device, WIDTH, HEIGHT, D3DFMT_X8R8G8B8,
            D3DPOOL_SYSTEMMEM, &copy, NULL), "CreateOffscreenPlainSurface");
    if (offscreen)
        check(IDirect3DDevice9_CreateRenderTarget(device, WIDTH, HEIGHT, D3DFMT_X8R8G8B8, 0, 0,
                FALSE, &surface, NULL), "CreateRenderTarget");
    if (once)
        check(IDirect3DDevice9_CreateRenderTarget(device, WIDTH, HEIGHT, D3DFMT_X8R8G8B8, 0, 0,
                FALSE, &once_surface, NULL), "CreateRenderTarget");
    for (unsigned int i = 0; i < count; i++)
        create_shader(i, seed);
    IDirect3DDevice9_SetFVF(device, D3DFVF_XYZRHW | D3DFVF_DIFFUSE);
    IDirect3DDevice9_SetRenderState(device, D3DRS_ZENABLE, FALSE);

    /* Warm up with fixed-function draws, then use the new shaders until all of them show. D9VK
     * compiles on its own thread; the readback waits for it, so the frame time includes a stall. */
    for (frame = 0; missing; frame++)
    {
        BOOL measured = frame >= WARMUP_FRAMES, last = FALSE;
        IDirect3DSurface9 *draw_target;
        double begin = now_ms();

        if (frame == WARMUP_FRAMES)
            start = begin;
        check(IDirect3DDevice9_GetBackBuffer(device, 0, 0, D3DBACKBUFFER_TYPE_MONO, &back),
                "GetBackBuffer");
        draw_target = measured && once ? once_surface : offscreen ? surface : back;
        if (offscreen)
            IDirect3DDevice9_SetRenderTarget(device, 0, draw_target);
        if (frame && (never || (keep && measured)))
            ; /* Draw over what the last frame left. */
        else
            IDirect3DDevice9_Clear(device, 0, NULL, D3DCLEAR_TARGET | D3DCLEAR_ZBUFFER, 0, 1.0f, 0);
        IDirect3DDevice9_BeginScene(device);
        for (unsigned int i = 0; i < count; i++)
        {
            IDirect3DDevice9_SetPixelShader(device, measured ? shaders[i] : NULL);
            draw_cell(i);
        }
        IDirect3DDevice9_EndScene(device);
        if (offscreen)
            IDirect3DDevice9_StretchRect(device, draw_target, NULL, back, NULL, D3DTEXF_NONE);
        if (both)
        {
            IDirect3DDevice9_SetRenderTarget(device, 0, back);
            IDirect3DDevice9_SetPixelShader(device, NULL);
            draw_cell(MAX_SHADERS - 1);
        }

        if (measured)
        {
            missing = read_cells(draw_target, copy, count, &hash);
            last = !missing || once || begin - start > 60000;
        }
        IDirect3DDevice9_Present(device, NULL, NULL, NULL, NULL);
        IDirect3DSurface9_Release(back);
        if (measured && now_ms() - begin > worst)
            worst = now_ms() - begin;
        if (last)
            break;
        Sleep(2);
    }
    printf("%s: %u shaders, worst frame %.0f ms, complete after %u frames and %.0f ms, image %016llx\n",
            target, count, worst, frame - WARMUP_FRAMES + 1, now_ms() - start, hash);
    if (missing)
        return printf("FAIL %u of %u cells missing\n", missing, count), 1;
    if (!strcmp(expected, "skip") && frame == WARMUP_FRAMES)
        return printf("FAIL the first frame waited for the shaders\n"), 1;
    if (!strcmp(expected, "wait") && frame != WARMUP_FRAMES)
        return printf("FAIL the first frame did not wait for the shaders\n"), 1;
    return 0;
}
