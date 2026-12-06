/* Prints the description of the first DXGI adapter, and returns 1 unless it is the one named
 * on the command line. smoke-connect.sh builds this as UplayWebCore.exe with the 32-bit DXVK,
 * so it checks both the [UplayWebCore.exe] section of config/dxvk.conf and that patches/dxvk-x32
 * 0001 copies the whole description (it used to come out cut in half). */
#define COBJMACROS
#include <windows.h>
#include <dxgi.h>
#include <stdio.h>
#include <wchar.h>

int wmain(int argc, wchar_t **argv)
{
    IDXGIFactory *factory;
    IDXGIAdapter *adapter;
    DXGI_ADAPTER_DESC desc;
    HRESULT hr = CreateDXGIFactory(&IID_IDXGIFactory, (void **)&factory);

    if (FAILED(hr))
    {
        printf("FAIL CreateDXGIFactory hr=%08lx\n", (unsigned long)hr);
        return 1;
    }
    if (IDXGIFactory_EnumAdapters(factory, 0, &adapter) != S_OK)
    {
        printf("FAIL no adapter\n");
        return 1;
    }
    hr = IDXGIAdapter_GetDesc(adapter, &desc);
    IDXGIAdapter_Release(adapter);
    IDXGIFactory_Release(factory);
    if (FAILED(hr))
    {
        printf("FAIL GetDesc hr=%08lx\n", (unsigned long)hr);
        return 1;
    }
    printf("adapter 0: %ls (vendor %04x, device %04x)\n", desc.Description, desc.VendorId, desc.DeviceId);
    if (argc > 1 && wcscmp(desc.Description, argv[1]))
    {
        printf("FAIL expected %ls\n", argv[1]);
        return 1;
    }
    return 0;
}
