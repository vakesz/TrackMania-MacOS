/* Print the face GDI picks for every font family it lists, regular and bold, upright and
 * italic, and for a few names that need a fallback. smoke-fonts.sh compares two runs. */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_FAMILIES 4096

static char families[MAX_FAMILIES][LF_FACESIZE];
static int count;

static int CALLBACK add_family(const LOGFONTA *font, const TEXTMETRICA *metrics, DWORD type, LPARAM param)
{
    (void)metrics;
    (void)type;
    (void)param;
    for (int i = 0; i < count; i++)
        if (!strcmp(families[i], font->lfFaceName)) return 1;
    if (count == MAX_FAMILIES) return 0;
    strcpy(families[count++], font->lfFaceName);
    return 1;
}

static int by_name(const void *a, const void *b)
{
    return strcmp(a, b);
}

static void print_face(HDC dc, const char *family, LONG weight, BYTE italic, BYTE charset)
{
    LOGFONTA wanted = {.lfHeight = -20, .lfWeight = weight, .lfItalic = italic, .lfCharSet = charset};
    const char *full = "no outline font", *style = "";
    OUTLINETEXTMETRICA *metrics = NULL;
    ABC widths[95];
    DWORD hash = 2166136261u;
    HGDIOBJ previous;
    HFONT font;
    UINT size;

    strcpy(wanted.lfFaceName, family);
    font = CreateFontIndirectA(&wanted);
    previous = SelectObject(dc, font);
    if ((size = GetOutlineTextMetricsA(dc, 0, NULL)) && (metrics = malloc(size)) &&
        GetOutlineTextMetricsA(dc, size, metrics))
    {
        full = (const char *)metrics + (size_t)metrics->otmpFullName;
        style = (const char *)metrics + (size_t)metrics->otmpStyleName;
    }
    memset(widths, 0, sizeof(widths));
    GetCharABCWidthsA(dc, 32, 126, widths);
    for (size_t i = 0; i < sizeof(widths); i++) hash = (hash ^ ((const BYTE *)widths)[i]) * 16777619u;
    printf("%s, weight %ld, italic %u, charset %u: %s, %s, %lu bytes, widths %08lx\n", family, weight,
           italic, charset, full, style, GetFontData(dc, 0, 0, NULL, 0), hash);
    free(metrics);
    SelectObject(dc, previous);
    DeleteObject(font);
}

int main(void)
{
    static const char *const others[] = {"", "MS Sans Serif", "MS Shell Dlg", "No Such Font", "System"};
    static const BYTE charsets[] = {ANSI_CHARSET,   DEFAULT_CHARSET, SHIFTJIS_CHARSET,
                                    GB2312_CHARSET, HANGEUL_CHARSET, RUSSIAN_CHARSET};
    LOGFONTA all = {.lfCharSet = DEFAULT_CHARSET};
    HDC dc = CreateCompatibleDC(NULL);

    EnumFontFamiliesExA(dc, &all, (FONTENUMPROCA)add_family, 0, 0);
    if (!count)
    {
        fprintf(stderr, "no font families\n");
        return 1;
    }
    qsort(families, count, sizeof(*families), by_name);
    for (int i = 0; i < count; i++)
        for (int style = 0; style < 4; style++)
            print_face(dc, families[i], style & 2 ? FW_BOLD : FW_NORMAL, style & 1, DEFAULT_CHARSET);
    for (size_t i = 0; i < ARRAYSIZE(others); i++)
        for (size_t j = 0; j < ARRAYSIZE(charsets); j++)
            print_face(dc, others[i], FW_NORMAL, 0, charsets[j]);
    DeleteDC(dc);
    return 0;
}
